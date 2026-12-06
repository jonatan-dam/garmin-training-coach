"""Recognise and decode FIT activity files with the official Garmin FIT SDK.

Stored objects are either a FIT file or a zip holding FIT files (the API's original-file
download, or a Garmin Connect export). Decoding applies the SDK profile's scale and offset;
fields holding FIT's "invalid" value are left out.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from garmin_fit_sdk import Decoder, Stream

# A zip member larger than this is not treated as a FIT activity (guards against zip bombs).
MAX_FIT_BYTES = 256 * 1024 * 1024


@dataclass
class FitActivity:
    """One decoded FIT activity file."""

    sha256: str
    file_id: dict[str, Any]
    sessions: list[dict] = field(default_factory=list)
    records: list[dict] = field(default_factory=list)
    laps: list[dict] = field(default_factory=list)
    sets: list[dict] = field(default_factory=list)
    errors: int = 0

    @property
    def identity(self) -> tuple:
        """Same activity recorded once: device serial number + file creation time."""
        serial, created = self.file_id.get("serial_number"), self.file_id.get("time_created")
        if serial is None or created is None:
            return ("sha256", self.sha256)
        return ("file_id", serial, created)

    @property
    def start_utc(self) -> datetime | None:
        starts = [s["start_time"] for s in self.sessions if s.get("start_time")]
        if starts:
            return min(starts)
        if self.records and self.records[0].get("timestamp"):
            return self.records[0]["timestamp"]
        return self.file_id.get("time_created")


def _decoder(data: bytes) -> Decoder:
    return Decoder(Stream.from_byte_array(bytearray(data)))


def decode(data: bytes) -> FitActivity | None:
    """Decode a FIT file; None if it is not a FIT activity file."""
    try:
        if not _decoder(data).is_fit():
            return None
        messages, errors = _decoder(data).read()
    except Exception:  # the SDK raises plain exceptions on malformed input
        return None
    file_ids = messages.get("file_id_mesgs") or [{}]
    if file_ids[0].get("type") != "activity":
        return None
    return FitActivity(
        sha256=hashlib.sha256(data).hexdigest(),
        file_id=file_ids[0],
        sessions=messages.get("session_mesgs", []),
        records=messages.get("record_mesgs", []),
        laps=messages.get("lap_mesgs", []),
        sets=messages.get("set_mesgs", []),
        errors=len(errors),
    )


def fit_members(data: bytes) -> list[bytes]:
    """FIT payloads in a stored object: the object itself, or the .fit members of a zip."""
    if not zipfile.is_zipfile(io.BytesIO(data)):
        return [data]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return [
                archive.read(info)
                for info in sorted(archive.infolist(), key=lambda i: i.filename)
                if info.filename.lower().endswith(".fit") and info.file_size <= MAX_FIT_BYTES
            ]
    except zipfile.BadZipFile:
        return []


def activity_payloads(data: bytes) -> list[FitActivity]:
    return [activity for member in fit_members(data) if (activity := decode(member))]
