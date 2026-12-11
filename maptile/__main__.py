"""Run MapTile, a local viewer and stitcher for overlapping screenshots."""

import argparse
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from os import fstat
from pathlib import Path
from queue import Empty, Full, Queue
from shutil import copyfileobj
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock, Thread
from time import sleep
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from .coverage import find_clean_rectangle
from .export import CLEAN_RECTANGLE, EXPORT_FILES, FULL_MOSAIC, ExportQueue, export_mosaic
from .images import SourceImages
from .imports import publish_screenshots, read_manifest, stage_screenshots
from .persistence import PROJECT_FILE, SAVED_FILES, SavedProject, read_preview, read_project, write_preview, write_project
from .picker import pick_folder, show_in_finder
from .project import IMAGE_TYPES, Mosaic, SavedLayoutMismatch
from .watch import Fingerprint, FolderWatcher


WEB = Path(__file__).with_name("web")
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8")}


def list_images(inputs):
    paths = []
    for path in inputs:
        if path.is_dir():
            paths.extend(sorted(item for item in path.iterdir() if item.is_file()
                                and item.suffix.lower() in IMAGE_TYPES and not item.name.startswith(".")))
        else:
            paths.append(path)
    return paths


def command_mosaic(paths, folder, mask_corner):
    saved = read_project(folder / PROJECT_FILE) if folder else None
    if saved and (mask_corner is None or mask_corner == saved.layout.mask_corner):
        mosaic = Mosaic(saved.inputs, saved.layout.mask_corner, progress=print, saved_layout=saved.layout,
                        require_saved_layout=True)
        if tuple(source.path for source in mosaic.sources) != saved.source_paths:
            raise ValueError("The screenshots no longer match the saved layout. Open the project to update it.")
        return mosaic, saved.revision
    return Mosaic(paths, mask_corner or (0, 0), progress=print), uuid4().hex


@dataclass(frozen=True)
class Snapshot:
    revision: str
    mosaic: Mosaic
    preview: bytes | None
    state: dict
    project_id: str | None


@dataclass(frozen=True)
class Activity:
    busy: bool
    message: str = ""
    files: int = 0
    completed: int = 0
    total: int = 0


class ProjectSelectionPending(Exception):
    """Yield the stitch worker to a project the user has selected."""


class ProjectChanged(Exception):
    """The project a request refers to is no longer active."""


@dataclass(frozen=True)
class ProjectTarget:
    folder: Path
    id: str = field(default_factory=lambda: uuid4().hex)


class Workspace:
    def __init__(self, folder=None, exports="exports"):
        self.snapshots = ()
        self.target = ProjectTarget(folder) if folder else None
        self.activity = Activity(True, "Reading screenshots")
        self.exports = ExportQueue(exports)
        self.images = SourceImages()
        self.project_path = folder / PROJECT_FILE if folder else None
        self.project_status = {"status": "waiting"} if folder else None
        self.project_writable = bool(folder)
        self.open_requests = Queue(maxsize=1)
        self.picker_lock = Lock()
        self.folder_lock = Lock()

    @property
    def folder(self):
        target = self.target
        return target.folder if target else None

    def current_target(self, expected):
        target = self.target
        if not target or target.id != expected:
            raise ProjectChanged("The active project changed.")
        return target

    def import_screenshots(self, expected, stream, files):
        target = self.current_target(expected)
        with TemporaryDirectory(prefix=".maptile-import-", dir=target.folder) as temporary:
            staged, skipped = stage_screenshots(stream, files, Path(temporary))
            with self.folder_lock:
                self.current_target(expected)
                imported = publish_screenshots(target.folder, staged)
        return {"imported": imported, "skipped": skipped}

    def _report(self, message, completed=0, total=0, *, files):
        self.activity = Activity(True, message, files, completed, total)
        if completed == total or completed % 25 == 0:
            count = f" {completed}/{total}" if total else ""
            print(message + count, flush=True)

    def build(self, paths, mask_corner, fingerprints=None, saved=None, *, just_created=False, restore_only=False):
        total_files = len(paths)

        def report(message, completed=0, total=0):
            if not self.open_requests.empty():
                raise ProjectSelectionPending
            self._report(message, completed, total, files=total_files)

        try:
            previous = self.snapshots[0].mosaic if self.snapshots else None
            mosaic = Mosaic(paths, mask_corner, on_progress=report,
                            previous=previous, fingerprints=fingerprints,
                            saved_layout=saved.layout if saved else None, require_saved_layout=restore_only,
                            images=self.images)
            if saved and saved.source_paths and not mosaic.sources:
                self.activity = Activity(False, "Could not read the saved screenshots. The layout file was kept.")
                return False
            source_paths = tuple(source.path for source in mosaic.sources)
            restored = bool(saved and mosaic.restored and tuple(paths) == saved.inputs
                            and source_paths == saved.source_paths)
            if restore_only and not restored:
                return False
            revision = saved.revision if restored else uuid4().hex
            preview = read_preview(self.folder, revision) if restored else None
            rendered_preview = preview is None and bool(mosaic.bounds)
            if rendered_preview:
                report("Rendering preview")
                preview = mosaic.preview()
            target = self.target
            snapshot = Snapshot(revision, mosaic, preview, mosaic.state(), target.id if target else None)
            if self.project_writable:
                try:
                    saved_at = saved.saved_at if restored else write_project(
                        self.project_path, revision, paths, source_paths, mosaic.history())
                except (OSError, ValueError) as error:
                    self.project_status = {"status": "error", "message": f"Project save failed. {error}"}
                    print(self.project_status["message"], flush=True)
                else:
                    self.project_status = {"status": "saved", "path": str(self.project_path),
                                           "restored": restored and not just_created, "saved_at": saved_at}
                    if rendered_preview:
                        try:
                            write_preview(self.folder, revision, preview)
                        except OSError as error:
                            print(f"Could not cache the overview: {error}", flush=True)
            self.snapshots = (snapshot, *self.snapshots[:1])
            self.activity = Activity(False)
            return True
        except ProjectSelectionPending:
            self.activity = Activity(True, "Opening project")
        except SavedLayoutMismatch:
            pass
        except Exception as error:
            self.activity = Activity(False, str(error))
            print(f"Could not build the mosaic: {error}", flush=True)
        return False

    def _restore_before_watching(self, watcher, saved, mask_corner):
        if not saved or not saved.source_paths or mask_corner != saved.layout.mask_corner:
            return False
        fingerprints = {}
        try:
            for path in saved.inputs:
                if not path.is_file():
                    return False
                fingerprints[path] = Fingerprint.of(path)
        except OSError:
            return False
        # The saved hashes and before/after fingerprints confirm these exact bytes.
        # Everything else still goes through the watcher's normal settling window.
        if not self.build(fingerprints, mask_corner, fingerprints=fingerprints, saved=saved, restore_only=True):
            return False
        watcher.stable = fingerprints
        return True

    def open_project(self, folder):
        folder = folder.resolve()
        saved = read_project(folder / PROJECT_FILE)
        if saved is None:
            raise ValueError("This folder does not contain a saved MapTile project.")
        if saved.inputs and not any(item.is_file() for item in saved.inputs):
            raise ValueError("Keep the original screenshots beside the saved project, then open it again.")
        target = ProjectTarget(folder)
        self.open_requests.put_nowait((target, saved, False))
        return target.id

    def new_project(self, parent, name):
        folder = parent.resolve() / name
        try:
            folder.mkdir()
        except FileExistsError as error:
            raise ValueError("That name is already in use here. Choose a different project name or location.") from error
        revision = uuid4().hex
        layout = Mosaic((), fingerprints={}, images=self.images).history()
        try:
            saved_at = write_project(folder / PROJECT_FILE, revision, (), (), layout)
        except OSError:
            try:
                folder.rmdir()
            except OSError:
                pass
            raise
        target = ProjectTarget(folder)
        self.open_requests.put_nowait((target, SavedProject(revision, saved_at, (), (), layout), True))
        return target.id

    def choose_project(self, name=None):
        if name is not None:
            name = name.strip()
            if not name or name.startswith(".") or not name.isprintable() or any(char in name for char in "/:"):
                raise ValueError("Enter a project name without a leading dot, slash, or colon.")
        if not self.picker_lock.acquire(blocking=False):
            raise Full
        try:
            if self.open_requests.full():
                raise Full
            folder = self.folder
            start = folder.parent if folder else Path.home()
            if name is None:
                chosen = pick_folder("Choose a saved MapTile project folder.", "Open Project", start)
                if chosen is not None:
                    return self.open_project(chosen)
            else:
                chosen = pick_folder(f"Choose where to create the folder “{name}”.", "Choose Location", start)
                if chosen is not None:
                    return self.new_project(chosen, name)
        finally:
            self.picker_lock.release()

    def watch(self, mask_corner):
        watcher = FolderWatcher(self.folder, IMAGE_TYPES) if self.folder else None
        saved = None
        restore_attempt = None
        just_created = False
        if watcher:
            print(f"Watching {self.folder}", flush=True)
            try:
                saved = read_project(self.project_path)
            except (OSError, ValueError) as error:
                self.project_writable = False
                self.project_status = {"status": "error", "path": str(self.project_path), "message": str(error)}
                print(error, flush=True)
        if mask_corner is None:
            mask_corner = saved.layout.mask_corner if saved else (0, 0)
        if watcher or self.activity.busy:
            self.activity = Activity(bool(saved), "Opening project" if saved else "")
        if self._restore_before_watching(watcher, saved, mask_corner):
            saved = None
        while True:
            try:
                target, saved_project, just_created = self.open_requests.get_nowait()
            except Empty:
                pass
            else:
                self.activity = Activity(True, "Opening project")
                self.snapshots = ()
                folder = target.folder
                self.project_path = folder / PROJECT_FILE
                self.project_writable = True
                self.project_status = {"status": "waiting", "path": str(self.project_path)}
                saved = saved_project
                restore_attempt = None
                mask_corner = saved.layout.mask_corner
                watcher = FolderWatcher(folder, IMAGE_TYPES)
                with self.folder_lock:
                    self.target = target
                print(f"Watching {folder}", flush=True)
                if self._restore_before_watching(watcher, saved, mask_corner):
                    saved = None
            if watcher:
                waiting = f"Waiting for {watcher.folder.name}"
                try:
                    with self.folder_lock:
                        update = watcher.scan()
                except OSError:
                    self.activity = Activity(False, waiting)
                else:
                    if saved:
                        update = None
                        if not watcher.pending and watcher.stable != restore_attempt:
                            order = dict.fromkeys((*saved.inputs, *watcher.stable))
                            stable = {path: watcher.stable[path] for path in order if path in watcher.stable}
                            watcher.stable = restore_attempt = stable
                            if saved.source_paths and not any(path in stable for path in saved.source_paths):
                                self.activity = Activity(False, "Waiting for the original screenshots to reopen the saved layout.")
                            else:
                                update = stable
                    if update is not None and self.build(update, mask_corner, fingerprints=update,
                                                         saved=saved, just_created=just_created):
                        saved = None
                        just_created = False
                    elif update is None and self.activity.message == waiting:
                        self.activity = Activity(bool(saved), "Opening project" if saved else "")
            sleep(0.45)

    def status(self, known_revision=None, known_project=None):
        snapshots = self.snapshots
        activity = self.activity
        target = self.target
        info = {"busy": activity.busy, "message": activity.message, "export": self.exports.status,
                "rectangle": self.exports.rectangle,
                "project": self.project_status,
                "image_cache": {"decoded": self.images.decoded.info(), "matching": self.images.features.info()},
                "watching": target.folder.name if target else None,
                "project_id": target.id if target else None}
        if activity.busy:
            info["progress"] = {"phase": activity.message, "files": activity.files,
                                "completed": activity.completed, "total": activity.total}
        if snapshots and snapshots[0].project_id == info["project_id"]:
            latest = snapshots[0]
            layout = {} if (latest.revision, latest.project_id) == (known_revision, known_project) else latest.state
            return {"status": "ready" if latest.preview else "empty",
                    "revision": latest.revision, **layout, **info}
        if activity.busy:
            return {"status": "building", **info}
        return {"status": "error" if activity.message and not self.folder else "empty", **info}


def handler(workspace):
    # Keep the UI paired with the routes loaded by this running server.
    static = {path: (mime, (WEB / file).read_bytes()) for path, (file, mime) in STATIC.items()}

    class Handler(BaseHTTPRequestHandler):
        def log_request(self, code="-", size="-"):
            if self.path.partition("?")[0] != "/api/state" or code != HTTPStatus.OK:
                super().log_request(code, size)

        def _headers(self, status, type_, length, filename):
            self.send_response(status)
            self.send_header("Content-Type", type_)
            self.send_header("Content-Length", length)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()

        def _send(self, status, type_, content, filename=None):
            self._headers(status, type_, len(content), filename)
            try:
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _json(self, data, status=HTTPStatus.OK):
            self._send(status, "application/json", json.dumps(data).encode())

        def _local_request(self):
            """Refuse requests from other sites, including DNS-rebinding pages."""
            host = self.headers.get("Host")
            allowed = (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")
            if (host not in allowed or self.headers.get("Origin") not in (None, f"http://{host}") or
                    self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")):
                self._json({"message": "Use the local MapTile page for project actions."}, HTTPStatus.FORBIDDEN)
                return False
            return True

        def do_POST(self):
            if self.path not in ("/api/export", "/api/export/rectangle", "/api/open", "/api/new", "/api/finder", "/api/import"):
                self._json({"message": "Page not found."}, HTTPStatus.NOT_FOUND)
                return
            if not self._local_request():
                return
            if self.path == "/api/import":
                self._import_files()
                return
            if self.headers.get_content_type() != "application/json":
                self._json({"message": "Expected a JSON request."}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 512:
                    raise ValueError
                request = json.loads(self.rfile.read(length))
                if not isinstance(request, dict):
                    raise ValueError
            except (TypeError, ValueError):
                self._json({"message": "The request could not be read."}, HTTPStatus.BAD_REQUEST)
                return
            if self.path == "/api/finder":
                try:
                    target = workspace.current_target(request.get("project"))
                    show_in_finder(target.folder)
                except ProjectChanged as error:
                    self._json({"message": str(error)}, HTTPStatus.CONFLICT)
                except (OSError, RuntimeError, ValueError) as error:
                    self._json({"message": str(error)}, HTTPStatus.BAD_REQUEST)
                else:
                    self._json({"status": "opened"})
                return
            if self.path in ("/api/open", "/api/new"):
                try:
                    name = request.get("name") if self.path == "/api/new" else None
                    if self.path == "/api/new" and not isinstance(name, str):
                        raise ValueError("Enter a name for the new project.")
                    selected = workspace.choose_project(name)
                except Full:
                    self._json({"message": "Finish choosing the current project first."}, HTTPStatus.CONFLICT)
                except (OSError, RuntimeError, ValueError) as error:
                    self._json({"message": str(error)}, HTTPStatus.BAD_REQUEST)
                else:
                    if selected:
                        self._json({"status": "opening", "project_id": selected}, HTTPStatus.ACCEPTED)
                    else:
                        self._json({"status": "cancelled"})
                return
            try:
                revision = request["revision"]
                if not isinstance(revision, str):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                self._json({"message": "Specify the mosaic revision to export."}, HTTPStatus.BAD_REQUEST)
                return
            snapshot = next((item for item in workspace.snapshots if item.revision == revision), None)
            if snapshot is None or not snapshot.preview:
                self._json({"message": "This mosaic revision is unavailable. Export the current mosaic."},
                           HTTPStatus.CONFLICT)
                return
            if self.path == "/api/export/rectangle":
                if workspace.exports.analyze_rectangle(snapshot.mosaic, revision):
                    self._json(workspace.exports.rectangle, HTTPStatus.ACCEPTED)
                else:
                    self._json({"message": "Another rectangle preview is still running."}, HTTPStatus.CONFLICT)
                return
            mode = request.get("mode", FULL_MOSAIC)
            if mode not in (FULL_MOSAIC, CLEAN_RECTANGLE):
                self._json({"message": "Choose an export mode."}, HTTPStatus.BAD_REQUEST)
                return
            try:
                started = workspace.exports.start(snapshot.mosaic, revision, mode)
            except ValueError as error:
                self._json({"message": str(error)}, HTTPStatus.CONFLICT)
                return
            if not started:
                self._json({"message": "An export is already running."}, HTTPStatus.CONFLICT)
                return
            self._json(workspace.exports.status, HTTPStatus.ACCEPTED)

        def _import_files(self):
            if self.headers.get_content_type() != "application/octet-stream":
                self._json({"message": "Expected a screenshot batch."}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0:
                    raise ValueError("The screenshot batch is empty.")
                project, files = read_manifest(self.rfile, length)
                result = workspace.import_screenshots(project, self.rfile, files)
            except ProjectChanged as error:
                self._json({"message": str(error)}, HTTPStatus.CONFLICT)
            except (OSError, ValueError) as error:
                self._json({"message": str(error)}, HTTPStatus.BAD_REQUEST)
            else:
                self._json(result, HTTPStatus.CREATED)

        def _export_file(self, url):
            route = url.split("/")
            if len(route) != 5:
                self._json({"message": "Export file not found."}, HTTPStatus.NOT_FOUND)
                return
            name = route[-1]
            path = workspace.exports.file(route[-2], name)
            if path is None:
                self._json({"message": "Export file not found."}, HTTPStatus.NOT_FOUND)
                return
            try:
                source = path.open("rb")
            except OSError:
                self._json({"message": "Export file unavailable."}, HTTPStatus.NOT_FOUND)
                return
            with source:
                self._headers(HTTPStatus.OK, EXPORT_FILES[name], fstat(source.fileno()).st_size, name)
                try:
                    copyfileobj(source, self.wfile, length=1024 * 1024)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def do_GET(self):
            if not self._local_request():
                return
            url = urlsplit(self.path)
            if url.path in static:
                mime, content = static[url.path]
                self._send(HTTPStatus.OK, mime, content)
                return
            if url.path == "/api/state":
                params = parse_qs(url.query)
                self._json(workspace.status(params.get("revision", [None])[0], params.get("project_id", [None])[0]))
                return
            if url.path.startswith("/api/export/"):
                self._export_file(url.path)
                return
            if url.path not in ("/api/preview", "/api/crop", "/api/detail"):
                self._json({"message": "Page not found."}, HTTPStatus.NOT_FOUND)
                return
            params = parse_qs(url.query)
            requested = params.get("revision", [None])[0]
            snapshot = next((item for item in workspace.snapshots
                             if requested is None or item.revision == requested), None)
            if snapshot is None:
                self._json({"message": "Mosaic version unavailable. Use the latest mosaic."},
                           HTTPStatus.CONFLICT if requested else HTTPStatus.SERVICE_UNAVAILABLE)
                return
            if snapshot.preview is None:
                self._json({"message": "There are no placed screenshots yet."}, HTTPStatus.NOT_FOUND)
                return
            if url.path == "/api/preview":
                self._send(HTTPStatus.OK, "image/png", snapshot.preview)
                return
            try:
                x, y, width, height = [int(params[key][0]) for key in ("x", "y", "width", "height")]
                content = snapshot.mosaic.crop(x, y, width, height, metadata=url.path == "/api/crop")
            except KeyError:
                self._json({"message": "Provide x, y, width, and height."}, HTTPStatus.BAD_REQUEST)
                return
            except ValueError as error:
                self._json({"message": str(error)}, HTTPStatus.BAD_REQUEST)
                return
            filename = f"maptile-{x}-{y}-{width}x{height}.png" if params.get("download") else None
            self._send(HTTPStatus.OK, "image/png", content, filename)

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, nargs="*", help="Screenshot files or folders. Omit to start without a project.")
    parser.add_argument("--no-project", action="store_true", help="Start the viewer without opening a folder.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--batch", action="store_true", help="Read a folder once instead of watching it.")
    parser.add_argument("--mask-corner", type=int, nargs=2, metavar=("WIDTH", "HEIGHT"),
                        help="Mask a top-left rectangle in every input.")
    one_shot = parser.add_mutually_exclusive_group()
    one_shot.add_argument("--crop", type=int, nargs=4, metavar=("X", "Y", "WIDTH", "HEIGHT"))
    one_shot.add_argument("--export", action="store_true", help="Save a full mosaic and exit.")
    parser.add_argument("--clean-rectangle", action="store_true", help="With --export, keep the largest fully covered rectangle.")
    parser.add_argument("--output", type=Path, help="Destination PNG for --crop.")
    parser.add_argument("--exports-dir", type=Path, default=Path("exports"),
                        help="Folder for exported mosaic bundles.")
    args = parser.parse_args()
    if bool(args.crop) != bool(args.output):
        parser.error("--crop and --output must be supplied together")
    if args.clean_rectangle and not args.export:
        parser.error("--clean-rectangle requires --export")
    if args.no_project and (args.inputs or args.crop or args.export):
        parser.error("--no-project opens the viewer without inputs")
    if not args.inputs and (args.batch or args.crop or args.export):
        parser.error("Supply screenshot files or a folder for --batch, --crop, or --export")
    mask_corner = tuple(args.mask_corner) if args.mask_corner is not None else None
    if mask_corner is not None and min(mask_corner) < 0:
        parser.error("--mask-corner dimensions must be nonnegative")
    inputs = args.inputs
    single_folder = inputs[0].resolve() if len(inputs) == 1 and inputs[0].is_dir() else None
    folder = None if args.batch else single_folder
    if args.export:
        def report(message, done=0, total=0):
            if done == total or done % 50 == 0:
                print(f"{message} {done}/{total}" if total else message, flush=True)

        try:
            mosaic, revision = command_mosaic(list_images(inputs), single_folder, mask_corner)
            rectangle = None
            if args.clean_rectangle:
                rectangle = find_clean_rectangle(mosaic, lambda done, total: report("Finding the clean rectangle", done, total))
            print(export_mosaic(mosaic, args.exports_dir, revision=revision, progress=report, rectangle=rectangle))
        except (OSError, ValueError) as error:
            parser.exit(1, f"MapTile: {error}\n")
        return
    if args.crop:
        paths = list_images(inputs)
        destination = args.output.resolve()
        if destination.name.casefold() in SAVED_FILES:
            parser.error("--output must be separate from saved project files")
        if any(source.resolve() == destination for source in paths):
            parser.error("--output must be separate from the input screenshots")
        try:
            mosaic, _ = command_mosaic(paths, single_folder, mask_corner)
            content = mosaic.crop(*args.crop)
        except (OSError, ValueError) as error:
            parser.exit(1, f"MapTile: {error}\n")
        temporary_path = None
        try:
            with NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(content)
            temporary_path.replace(destination)
        finally:
            if temporary_path:
                temporary_path.unlink(missing_ok=True)
        print(destination)
        return

    workspace = Workspace(folder, exports=args.exports_dir)

    def run_workspace():
        if inputs and not folder:
            workspace.build(list_images(inputs), mask_corner or (0, 0))
        workspace.watch(mask_corner)

    with ThreadingHTTPServer(("127.0.0.1", args.port), handler(workspace)) as server:
        Thread(target=run_workspace, daemon=True).start()
        print(f"MapTile · http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
