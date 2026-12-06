"""Content-addressed store for immutable original data.

Each object is saved byte-for-byte under ``<root>/<source>/<kind>/<sha[:2]>/<sha><suffix>``.
Storing identical bytes twice is a no-op; changed content is a new object, so earlier
snapshots are never overwritten.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class StoredObject:
    sha256: str
    relpath: str  # relative to the store root, with forward slashes
    is_new: bool


class RawStore:
    def __init__(self, root: Path):
        self.root = root

    def put(self, data: bytes, source: str, kind: str, suffix: str = ".json") -> StoredObject:
        digest = hashlib.sha256(data).hexdigest()
        relpath = f"{source}/{kind}/{digest[:2]}/{digest}{suffix}"
        path = self.root / relpath
        if path.exists():
            return StoredObject(digest, relpath, is_new=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        return StoredObject(digest, relpath, is_new=True)

    def read(self, relpath: str) -> bytes:
        return (self.root / relpath).read_bytes()
