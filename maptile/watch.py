"""Poll a local input folder and publish only settled filesystem changes."""

from dataclasses import dataclass
from pathlib import Path
from time import monotonic


@dataclass(frozen=True)
class Fingerprint:
    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int

    @classmethod
    def of(cls, path):
        stat = path.stat()
        return cls(stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


class FolderWatcher:
    def __init__(self, folder, suffixes, settle_seconds=0.9):
        self.folder = Path(folder)
        self.suffixes = suffixes
        self.settle_seconds = settle_seconds
        self.stable = {}
        self.pending = {}

    def scan(self):
        """Return a new ordered snapshot when a change has settled."""
        now = monotonic()
        observed = {}
        for path in sorted(self.folder.iterdir()):
            if path.name.startswith(".") or path.suffix.lower() not in self.suffixes:
                continue
            try:
                if path.is_file():
                    observed[path] = Fingerprint.of(path)
            except FileNotFoundError:
                continue

        paths = dict.fromkeys((*self.stable, *observed))
        next_snapshot = self.stable.copy()
        self.pending = {path: state for path, state in self.pending.items() if path in paths}
        for path in paths:
            latest = observed.get(path)
            if latest == self.stable.get(path):
                self.pending.pop(path, None)
                continue
            previous = self.pending.get(path)
            if previous is None or previous[0] != latest:
                self.pending[path] = (latest, now)
                continue
            if now - previous[1] < self.settle_seconds:
                continue
            if latest is None:
                next_snapshot.pop(path, None)
            else:
                next_snapshot[path] = latest
            del self.pending[path]

        if next_snapshot == self.stable:
            return None
        self.stable = next_snapshot
        return next_snapshot
