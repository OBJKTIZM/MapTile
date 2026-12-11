"""Save and reopen watched-folder layouts and their registration evidence."""

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from os import fsync
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import numpy as np

from .alignment import Candidate
from .project import IMAGE_TYPES, LayoutHistory

PROJECT_FILE = ".maptile.json"
PREVIEW_FILE = ".maptile.preview"
# Projects saved before the MapTile rename. They are read once and replaced on the next save.
LEGACY_PROJECT_FILE = ".map-scan.json"
LEGACY_PREVIEW_FILE = ".map-scan.preview"
SAVED_FILES = (PROJECT_FILE, PREVIEW_FILE, LEGACY_PROJECT_FILE, LEGACY_PREVIEW_FILE)
SCHEMA_VERSION = 1
HASH = re.compile(r"[a-f0-9]{64}")
REVISION = re.compile(r"[a-f0-9]{32}")


@dataclass(frozen=True)
class SavedProject:
    revision: str
    saved_at: str
    inputs: tuple[Path, ...]
    source_paths: tuple[Path, ...]
    layout: LayoutHistory


def _input_path(folder, name):
    if not isinstance(name, str) or Path(name).name != name or Path(name).suffix.lower() not in IMAGE_TYPES:
        raise ValueError("Invalid input filename in the saved project.")
    return folder / name


def _matrix(data):
    matrix = np.asarray(data, dtype=float)
    if (matrix.shape != (3, 3) or not np.isfinite(matrix).all() or
            not np.array_equal(matrix[2], [0, 0, 1]) or
            not np.linalg.det(matrix[:2, :2]) > 0):
        raise ValueError("Invalid placement transform in the saved project.")
    return matrix


def _decode_match(data):
    if data is None:
        return None
    left = np.asarray(data["left_points"], dtype=float).reshape(-1, 2)
    right = np.asarray(data["right_points"], dtype=float).reshape(-1, 2)
    withheld = np.asarray(data["withheld"], dtype=bool) if data["withheld"] is not None else None
    rms = float(data["rms"])
    maximum = float(data["maximum"])
    if (left.shape != right.shape or not np.isfinite(left).all() or not np.isfinite(right).all() or
            (withheld is not None and withheld.shape != (len(left),)) or
            not np.isfinite([rms, maximum]).all() or min(rms, maximum) < 0 or
            (data["validated"] and not len(left))):
        raise ValueError("Invalid alignment evidence in the saved project.")
    return Candidate(_matrix(data["matrix"]), left, right, str(data["model"]), rms, maximum,
                     str(data["reason"]), bool(data["validated"]), withheld)


def _encode_match(match):
    if match is None:
        return None
    return {"matrix": match.matrix.tolist(), "left_points": match.left_points.tolist(),
            "right_points": match.right_points.tolist(), "model": match.model, "rms": match.rms,
            "maximum": match.maximum, "reason": match.reason, "validated": match.validated,
            "withheld": match.withheld.tolist() if match.withheld is not None else None}


def read_project(path):
    """Return None for a new folder. Leave unreadable project files in place."""
    folder = path.parent
    try:
        contents = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if path.name != PROJECT_FILE:
            return None
        path = path.with_name(LEGACY_PROJECT_FILE)
        try:
            contents = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
    try:
        record = json.loads(contents)
        if record["schema_version"] != SCHEMA_VERSION:
            raise ValueError("Unsupported saved project version.")
        if not REVISION.fullmatch(record["revision"]):
            raise ValueError("Invalid layout revision in the saved project.")
        inputs = tuple(_input_path(folder, name) for name in record["inputs"])
        source_paths = tuple(_input_path(folder, source["file"]) for source in record["sources"])
        hashes = tuple(source["sha256"] for source in record["sources"])
        hash_set = set(hashes)
        if len(hash_set) != len(hashes) or any(not HASH.fullmatch(digest) for digest in hashes):
            raise ValueError("Invalid source hashes in the saved project.")
        if len(set(inputs)) != len(inputs) or len(set(source_paths)) != len(source_paths) or not set(source_paths) <= set(inputs):
            raise ValueError("Invalid source order in the saved project.")
        mask = tuple(record["mask_corner"])
        if len(mask) != 2 or any(type(value) is not int or value < 0 for value in mask):
            raise ValueError("Invalid source mask in the saved project.")

        def pair_key(a, b):
            if a not in hash_set or b not in hash_set or a == b:
                raise ValueError("Invalid match references in the saved project.")
            return a, b

        matches = {pair_key(a, b): _decode_match(match) for a, b, match in record["matches"]}
        screened = {pair_key(a, b): float(score) for a, b, score in record["screened"]}
        if any(not np.isfinite(score) or score < 0 for score in screened.values()):
            raise ValueError("Invalid neighbor screening evidence in the saved project.")
        placements = {int(index): _matrix(matrix) for index, matrix in record["placements"]}
        if not set(placements) <= set(range(len(hashes))) or (hashes and (
                0 not in placements or not np.array_equal(placements[0], np.eye(3)))):
            raise ValueError("Invalid project anchor in the saved project.")
        order = tuple((a, b) for a, b in record["join_order"])
        used = frozenset((a, b) for a, b in record["used_joins"])
        if len(set(order)) != len(order) or any(
                not 0 <= a < b < len(hashes) or matches.get((hashes[a], hashes[b])) is None
                for a, b in order):
            raise ValueError("Invalid join order in the saved project.")
        if not used <= set(order) or any(a not in placements or b not in placements for a, b in used):
            raise ValueError("Invalid layout joins in the saved project.")
        history = LayoutHistory(mask, hashes, placements, order, used, matches, screened, record["refinement"])
        return SavedProject(record["revision"], str(record["saved_at"]), inputs, source_paths, history)
    except (KeyError, TypeError, ValueError, IndexError, OverflowError) as error:
        raise ValueError(f"Could not load {path.name}. {error}") from error


def write_project(path, revision, inputs, source_paths, history):
    """Publish a new project record atomically beside the watched inputs."""
    saved_at = datetime.now(timezone.utc).isoformat()
    record = {
        "schema_version": SCHEMA_VERSION,
        "revision": revision,
        "saved_at": saved_at,
        "inputs": [source.name for source in inputs],
        "sources": [{"file": source.name, "sha256": digest}
                    for source, digest in zip(source_paths, history.source_hashes, strict=True)],
        "mask_corner": history.mask_corner,
        "placements": [[index, transform.tolist()] for index, transform in sorted(history.placements.items())],
        "join_order": history.join_order,
        "used_joins": sorted(history.used_pairs),
        "matches": [[a, b, _encode_match(value)] for (a, b), value in history.matches.items()],
        "screened": [[a, b, score] for (a, b), score in history.screened.items()],
        "refinement": history.refinement,
    }
    pending = None
    try:
        with NamedTemporaryFile(mode="w", dir=path.parent, prefix=".maptile-", suffix=".tmp",
                                encoding="utf-8", delete=False) as stream:
            pending = Path(stream.name)
            json.dump(record, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            fsync(stream.fileno())
        pending.replace(path)
        if path.name == PROJECT_FILE:
            path.with_name(LEGACY_PROJECT_FILE).unlink(missing_ok=True)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
    return saved_at


def read_preview(folder, revision):
    for name in (PREVIEW_FILE, LEGACY_PREVIEW_FILE):
        try:
            content = (folder / name).read_bytes()
            break
        except OSError:
            continue
    else:
        return None
    png = content[64:]
    if content[:32] == revision.encode("ascii") and content[32:64] == sha256(png).digest() and png:
        return png
    return None


def write_preview(folder, revision, png):
    pending = None
    try:
        with NamedTemporaryFile(dir=folder, prefix=".maptile-preview-", delete=False) as stream:
            pending = Path(stream.name)
            stream.write(revision.encode("ascii") + sha256(png).digest())
            stream.write(png)
        pending.replace(folder / PREVIEW_FILE)
        (folder / LEGACY_PREVIEW_FILE).unlink(missing_ok=True)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
