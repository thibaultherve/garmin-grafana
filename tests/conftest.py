"""The bench's seam: recorded responses in, a real InfluxDB 1.11 out, and tests that read it.

One InfluxDB is started in Docker for the whole session; every test writes into its own database.
The fetcher runs in a subprocess per run, because it keeps state in module globals, as upstream
wrote it, and two versions of it cannot share one interpreter.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
import requests

from bench.influx import Influx
from bench.replay import Recording

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "recorded"
ARCHIVE_TAG = "archive/extended-fetch-fields"

#: The three recorded days, after anonymisation.
DAY_TWO_GPS = "2023-12-12"      # a run and a walk with stops
DAY_STRUCTURED = "2023-12-21"   # a structured run, and a strength session
DAY_LONG = "2024-01-02"         # a long run
DAYS = (DAY_TWO_GPS, DAY_STRUCTURED, DAY_LONG)
RUN_ID, WALK_ID = 1000000003, 1000000004


@pytest.fixture(scope="session")
def influx():
    with Influx() as server:
        yield server


@pytest.fixture
def db(influx: Influx) -> str:
    return f"t_{uuid.uuid4().hex[:10]}"


@pytest.fixture(scope="session")
def archive(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A checkout of the archived branch, to run the old fetcher on the same inputs."""
    if subprocess.run(["git", "rev-parse", "--verify", "--quiet", ARCHIVE_TAG], cwd=ROOT).returncode:
        pytest.skip(f"the tag {ARCHIVE_TAG} is not in this clone")
    tree = tmp_path_factory.mktemp("archive") / "tree"
    subprocess.run(["git", "worktree", "add", "--detach", str(tree), ARCHIVE_TAG], cwd=ROOT, check=True, capture_output=True)
    yield tree
    subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=ROOT, capture_output=True)


def cycle(day: str, *, services: tuple[str, ...] = (), hidden: tuple[int, ...] = ()) -> dict[str, Any]:
    return {"start": day, "end": day, "faults": {"services": list(services), "hidden_activities": list(hidden)}}


def run(influx: Influx, db: str, cycles: list[dict[str, Any]], *, source: Path = ROOT,
        fixtures: Path = FIXTURES, env: dict[str, str] | None = None, tmp: Path | None = None) -> None:
    scenario = (tmp or Path(os.environ.get("TEMP", "/tmp"))) / f"scenario-{uuid.uuid4().hex[:8]}.json"
    scenario.write_text(json.dumps({"cycles": cycles}), encoding="utf-8")
    command = [sys.executable, "-m", "bench.run", "--source", str(source), "--fixtures", str(fixtures),
               "--influx", influx.address, "--db", db, "--scenario", str(scenario)]
    for key, value in (env or {}).items():
        command += ["--env", f"{key}={value}"]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                            env={**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": str(ROOT)})
    scenario.unlink(missing_ok=True)
    assert result.returncode == 0, result.stderr[-3000:]


def rows(influx: Influx, db: str, q: str) -> list[dict[str, Any]]:
    out = []
    for result in influx.query(db, q):
        for series in result.get("series", []):
            for values in series["values"]:
                out.append({**(series.get("tags") or {}), **dict(zip(series["columns"], values))})
    return out


def count(influx: Influx, db: str, q: str) -> int:
    found = rows(influx, db, q)
    return int(found[0]["count"]) if found else 0


@pytest.fixture
def fixtures_copy(tmp_path: Path) -> Path:
    target = tmp_path / "recorded"
    shutil.copytree(FIXTURES, target)
    return target


def write_lines(influx: Influx, db: str, lines: str) -> None:
    """Seed a database with line protocol, nanosecond timestamps."""
    influx.query(db, f'CREATE DATABASE "{db}"', method="POST")
    requests.post(f"http://{influx.address}/write", params={"db": db}, data=lines.encode(), timeout=30).raise_for_status()


def rewrite_garmin(fixtures: Path, path_part: str, change) -> None:
    """Change the recorded Garmin answers whose path contains `path_part`: a case the real outings
    do not hold, built from them."""
    recording = Recording(fixtures)
    exchanges = recording.lines("garmin.jsonl")
    for exchange in exchanges:
        if path_part in exchange["path"] and "body" in exchange:
            exchange["body"] = json.dumps(change(json.loads(exchange["body"])))
    recording.write_lines("garmin.jsonl", exchanges)
