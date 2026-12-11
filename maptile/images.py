"""Bounded image caches and temporary, read-only copies of imported bytes."""

from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import BoundedSemaphore, Lock
from weakref import WeakValueDictionary, finalize

import numpy as np
from PIL import Image, ImageCms, ImageFilter, ImageOps

from .watch import Fingerprint


MIB = 1024**2


class ImageCache:
    """Share recent pixels across requests and coalesce concurrent cache misses."""

    def __init__(self, max_bytes):
        self.max_bytes = max_bytes
        self._entries = OrderedDict()
        self._loading = {}
        self._lock = Lock()
        self._bytes = 0
        self._hits = self._misses = self._evictions = 0

    def get(self, key, load, size_of):
        with self._lock:
            if key in self._entries:
                self._hits += 1
                self._entries.move_to_end(key)
                return self._entries[key][0]
            pending = self._loading.get(key)
            if pending is None:
                task = Future()
                self._loading[key] = task
                self._misses += 1
        if pending is not None:
            return pending.result()

        try:
            value = load()
            size = size_of(value)
        except BaseException as error:
            with self._lock:
                del self._loading[key]
            task.set_exception(error)
            raise
        with self._lock:
            if size <= self.max_bytes:
                while self._bytes + size > self.max_bytes:
                    _, (_, removed) = self._entries.popitem(last=False)
                    self._bytes -= removed
                    self._evictions += 1
                self._entries[key] = (value, size)
                self._bytes += size
            del self._loading[key]
        task.set_result(value)
        return value

    def info(self):
        with self._lock:
            return {"bytes": self._bytes, "limit": self.max_bytes, "entries": len(self._entries),
                    "hits": self._hits, "misses": self._misses, "evictions": self._evictions}


@dataclass(frozen=True)
class ImageBacking:
    path: Path
    content_hash: str
    size: tuple[int, int]
    profile: bytes | None


@dataclass(frozen=True)
class Source:
    path: Path
    backing: ImageBacking
    mask_corner: tuple[int, int]

    @property
    def size(self):
        return self.backing.size

    @property
    def profile(self):
        return self.backing.profile

    @property
    def content_hash(self):
        return self.backing.content_hash

    @property
    def cache_key(self):
        return self.content_hash, self.mask_corner


class SourceImages:
    def __init__(self, decoded_bytes=256 * MIB, feature_bytes=320 * MIB):
        self.decoded = ImageCache(decoded_bytes)
        self.features = ImageCache(feature_bytes)
        # The 1/8-scale screening thumbnails stay apart from the large features, so a busy
        # feature cache never forces a full decode just to rebuild a thumbnail.
        self.thumbnails = ImageCache(64 * MIB)
        self._backings = WeakValueDictionary()
        self._decoding = BoundedSemaphore(2)

    @cached_property
    def directory(self):
        return TemporaryDirectory(prefix="maptile-sources-")

    @cached_property
    def srgb(self):
        return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))

    def import_source(self, path, mask_corner, expected=None, known_hashes=frozenset()):
        # Pin the exact compressed bytes so edits and deletions in the watched
        # folder cannot change a revision currently being viewed or exported.
        expected = expected if expected is not None else Fingerprint.of(path)
        if Fingerprint.of(path) != expected:
            raise OSError("File changed while waiting to be read")
        staged = None
        digest = sha256()
        try:
            with NamedTemporaryFile(dir=self.directory.name, delete=False) as copy:
                staged = Path(copy.name)
                with path.open("rb") as original:
                    while chunk := original.read(MIB):
                        digest.update(chunk)
                        copy.write(chunk)
            if Fingerprint.of(path) != expected:
                raise OSError("File changed while it was being read")
            identity = digest.hexdigest()
            backing = self._backings.get(identity)
            if backing is None:
                with self._decoding, Image.open(staged) as opened:
                    width, height = opened.size
                    orientation = opened.getexif().get(274, 1)
                    size = (height, width) if orientation in (5, 6, 7, 8) else (width, height)
                    profile = opened.info.get("icc_profile")
                    if identity not in known_hashes:
                        opened.load()
                backing = ImageBacking(staged, identity, size, profile)
                finalize(backing, staged.unlink, missing_ok=True)
                staged = None
                self._backings[identity] = backing
            return Source(path, backing, mask_corner)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)

    def rgba(self, source, convert_profile=False):
        convert_profile = convert_profile and bool(source.profile)

        def load():
            if convert_profile:
                raw = self.rgba(source)
                profile = ImageCms.ImageCmsProfile(BytesIO(source.profile))
                result = ImageCms.profileToProfile(raw.convert("RGB"), profile, self.srgb,
                                                   outputMode="RGB").convert("RGBA")
                result.putalpha(raw.getchannel("A"))
                return result
            with self._decoding, Image.open(source.backing.path) as opened:
                result = ImageOps.exif_transpose(opened).convert("RGBA")
            width, height = result.size
            mw, mh = source.mask_corner
            if mw and mh:
                alpha = result.getchannel("A")
                alpha.paste(0, (0, 0, min(width, mw), min(height, mh)))
                result.putalpha(alpha)
            return result

        return self.decoded.get(("rgba", source.cache_key, convert_profile), load,
                                lambda image: image.width * image.height * 4)

    def level(self, source, factor, convert_profile=False):
        """A box-filtered 1/factor copy for overviews, kept with the matching data."""
        def load():
            image = self.rgba(source, convert_profile)
            return image.reduce(factor) if factor > 1 else image

        return self.features.get(("level", source.cache_key, factor, bool(convert_profile and source.profile)),
                                 load, lambda image: image.width * image.height * 4)

    def safe_alpha(self, source, image, factor=1):
        def load():
            alpha = image.getchannel("A")
            width, height = alpha.size
            if alpha.getextrema() == (255, 255):
                alpha = Image.new("L", (width, height))
                if width > 4 and height > 4:
                    alpha.paste(255, (2, 2, width - 2, height - 2))
                return alpha
            alpha = alpha.filter(ImageFilter.MinFilter(5))
            alpha.paste(0, (0, 0, min(2, width), height))
            alpha.paste(0, (max(width - 2, 0), 0, width, height))
            alpha.paste(0, (0, 0, width, min(2, height)))
            alpha.paste(0, (0, max(0, height - 2), width, height))
            return alpha

        cache = self.decoded if factor == 1 else self.features
        return cache.get(("safe-alpha", source.cache_key, factor), load, lambda mask: mask.width * mask.height)

    def gray(self, source):
        # Decode without caching the RGBA copy: alignment needs one byte per pixel, not four.
        def load():
            with self._decoding, Image.open(source.backing.path) as opened:
                return np.asarray(ImageOps.exif_transpose(opened).convert("RGBA").convert("L"))

        return self.decoded.get(("gray", source.cache_key), load, lambda array: array.nbytes)
