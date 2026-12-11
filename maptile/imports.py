"""Stage a dropped batch before publishing it to a watched folder."""

import json
import os
from pathlib import Path

from PIL import Image

from .project import IMAGE_TYPES


MAX_MANIFEST = 256 * 1024
COPY_CHUNK = 1024 * 1024


def read_manifest(stream, length):
    header = stream.readline(min(length, MAX_MANIFEST + 1))
    if not header.endswith(b"\n") or len(header) > MAX_MANIFEST:
        raise ValueError("Could not read the screenshot batch.")
    try:
        manifest = json.loads(header)
        project, files = manifest["project"], manifest["files"]
        if not isinstance(project, str) or not isinstance(files, list) or not files:
            raise ValueError
        if any(not isinstance(file, dict) or not isinstance(file.get("name"), str) or
               type(file.get("size")) is not int or file["size"] < 0 for file in files):
            raise ValueError
        if len(header) + sum(file["size"] for file in files) != length:
            raise ValueError
    except (TypeError, KeyError, ValueError) as error:
        raise ValueError("Could not read the screenshot batch.") from error
    return project, files


def stage_screenshots(stream, files, temporary):
    staged, skipped = [], 0
    for index, file in enumerate(files):
        name, remaining = file["name"], file["size"]
        supported = (remaining and name.isprintable() and not name.startswith(".") and
                     Path(name).name == name and Path(name).suffix.lower() in IMAGE_TYPES)
        path = temporary / str(index)
        with path.open("wb") as output:
            while remaining:
                chunk = stream.read(min(remaining, COPY_CHUNK))
                if not chunk:
                    raise ValueError("The screenshot upload was interrupted. Drop the batch again.")
                if supported:
                    output.write(chunk)
                remaining -= len(chunk)
        if supported:
            try:
                with Image.open(path, formats=("PNG", "JPEG")) as image:
                    image.verify()
            except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
                supported = False
        if supported:
            staged.append((name, path))
        else:
            skipped += 1
    return staged, skipped


def publish_screenshots(folder, staged):
    """Publish all staged files while the workspace holds the watcher lock."""
    published = []
    name_limit = os.pathconf(folder, "PC_NAME_MAX")
    try:
        for name, source in staged:
            path = Path(name)
            destination = folder / path
            count = 1
            while True:
                try:
                    with destination.open("xb"):
                        pass
                except FileExistsError:
                    count += 1
                    suffix = f" ({count}){path.suffix}"
                    stem = path.stem.encode()[:name_limit - len(suffix.encode())].decode(errors="ignore")
                    destination = folder / (stem + suffix)
                else:
                    published.append(destination)
                    source.replace(destination)
                    break
    except OSError:
        for destination in published:
            destination.unlink(missing_ok=True)
        raise
    return len(published)
