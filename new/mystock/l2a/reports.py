"""Exclusive collision-safe compact JSON reports for L2a commands."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso_timestamp(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def safe_error_message(error: BaseException) -> str:
    message = str(error)
    lowered = message.lower()
    if any(
        marker in lowered
        for marker in (
            "api_key",
            "api key",
            "crtfc_key",
            "secret",
            "credential",
            "password",
            "token",
            "bearer",
            "authorization",
            "access_key",
            "private_key",
            "raw_file",
        )
    ):
        return "sensitive details redacted"
    return message


@dataclass(slots=True)
class ReportReservation:
    path: Path
    descriptor: int

    def write(self, payload: dict[str, Any]) -> None:
        if self.descriptor < 0:
            raise RuntimeError("report reservation already written")
        with os.fdopen(self.descriptor, "w", encoding="utf-8") as stream:
            json.dump(
                payload,
                stream,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            stream.write("\n")
        self.descriptor = -1


def reserve_report(logs_dir: Path) -> ReportReservation:
    """Reserve one report filename by exclusive creation before validation."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    stem = f"l2a-{utcnow():%y%m%d-%H%M%S}"
    sequence = 1
    while True:
        suffix = "" if sequence == 1 else f"-{sequence:02d}"
        path = logs_dir / f"{stem}{suffix}.json"
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            sequence += 1
            continue
        return ReportReservation(path, descriptor)
