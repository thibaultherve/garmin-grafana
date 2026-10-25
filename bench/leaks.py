"""Check that fixtures leak nothing personal, without knowing the secret that anonymised them.

    python -m bench.leaks tests/fixtures/recorded

It holds the fixtures to what anonymisation promises, whatever the shift was:
- no date after `LAST_FAKE_YEAR`: the real outings are recent, the fixtures sit years earlier;
- no position in the northern hemisphere: latitudes are mirrored, and the athlete lives north;
- no Garmin identifier of the real size (activity ids are 11 digits, fakes are 10);
- no display name (a UUID), no token, no serial number in the FIT files.
"""

from __future__ import annotations

import io
import json
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from fitparse import FitFile

from bench.replay import Recording

LAST_FAKE_YEAR = 2024
DATE = re.compile(r"\b(\d{4})-\d{2}-\d{2}")
UUID = re.compile(r"(?!00000000-)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
REAL_ID = re.compile(r"(?<![\d.])\d{11}(?![\d.])")
TOKEN = re.compile(r"eyJ[A-Za-z0-9_-]{10,}|di_token|refresh_token|access_token")
EPOCH_MS_REAL = 1_735_689_600_000  # 2025-01-01T00:00Z


def _walk(value: Any, key: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for k, item in value.items():
            yield k, k
            yield from _walk(item, k)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item, key)
    else:
        yield key, value


def _text_leaks(where: str, text: str) -> list[str]:
    found = []
    for match in DATE.finditer(text):
        if int(match.group(1)) > LAST_FAKE_YEAR:
            found.append(f"{where}: date {match.group(0)}")
    for pattern, label in ((UUID, "display name"), (REAL_ID, "real-sized id"), (TOKEN, "token")):
        if pattern.search(text):
            found.append(f"{where}: {label} {pattern.search(text).group(0)[:16]}")
    return found


def _json_leaks(where: str, body: Any) -> list[str]:
    found = []
    for key, value in _walk(body):
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and ("atitude" in key or key == "lat") and value > 0:
            found.append(f"{where}: {key}={value} is north")
        if isinstance(value, int) and EPOCH_MS_REAL <= value < 2_100_000_000_000:
            found.append(f"{where}: {key}={value} is a recent epoch")
    return found


def _fit_leaks(where: str, data: bytes) -> list[str]:
    found = []
    fit = FitFile(io.BytesIO(data))
    for message in fit.get_messages():
        for field in message.fields:
            value = field.value
            if isinstance(value, datetime) and value.year > LAST_FAKE_YEAR:
                found.append(f"{where}: {message.name}.{field.name}={value}")
            if field.units == "semicircles" and "lat" in field.name and isinstance(value, int) and value > 0:
                found.append(f"{where}: {message.name}.{field.name} is north")
            if field.name == "serial_number" and value not in (None, 0):
                found.append(f"{where}: {message.name}.serial_number={value}")
    return found


def leaks(folder: Path) -> list[str]:
    recording = Recording(folder)
    found: list[str] = []
    for name in ("garmin.jsonl", "http.jsonl", "meta.json"):
        path = folder / name
        if path.exists():
            found += _text_leaks(name, path.read_text(encoding="utf-8"))
    for index, exchange in enumerate(recording.lines("garmin.jsonl") + recording.lines("http.jsonl")):
        where = f"exchange {index} {exchange.get('path') or exchange.get('service')}"
        if "body" in exchange:
            try:
                found += _json_leaks(where, json.loads(exchange["body"]))
            except json.JSONDecodeError:
                pass
        if exchange.get("json"):
            found += _json_leaks(where + " request", exchange["json"])
        if "file" in exchange:
            with zipfile.ZipFile(io.BytesIO(recording.body(exchange))) as archive:
                for name in archive.namelist():
                    found += _text_leaks(f"{where} {name}", name)
                    if name.lower().endswith(".fit"):
                        found += _fit_leaks(f"{where} {name}", archive.read(name))
    return found


if __name__ == "__main__":
    problems = leaks(Path(sys.argv[1]))
    print("\n".join(problems[:50]) or "no leak found")
    sys.exit(1 if problems else 0)
