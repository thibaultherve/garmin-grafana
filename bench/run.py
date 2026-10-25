"""Run one version of the fetcher, cycle by cycle, against recorded or live services.

    python -m bench.run --source <checkout> --fixtures <recording> --influx localhost:8086 \
        --db bench_new --scenario <scenario.json>

`--source` is a checkout of the fork: the archived branch or the new one, so both run on the same
inputs. A scenario lists the fetch cycles to run, each with the faults to inject:

    {"cycles": [{"start": "2024-06-01", "end": "2024-06-01",
                 "faults": {"services": ["valhalla"], "hidden_activities": [1000000002]}}]}

`--record` runs against Garmin, Open-Meteo and Valhalla for real and writes the recording instead.
It never logs in: it resumes a token set that is already there, and stops if there is none.

The fetcher is imported, not launched, because its loop sleeps and waits for the watch; each cycle
calls its `fetch_write_bulk`, which is what one turn of that loop does.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any

import requests

from bench.replay import Faults, Recording, RecordingHTTP, RecordingSession, ReplayHTTP, ReplaySession

#: The selection running on the NAS, plus `cycling_dynamics`, which the archived branch ignores.
FETCH_SELECTION = (
    "daily_avg,sleep,steps,heartrate,stress,breathing,hrv,fitness_age,vo2,activity,race_prediction,"
    "body_composition,lifestyle,training_status,training_readiness,hill_score,endurance_score,"
    "lactate_threshold,zones,weather,cycling_dynamics"
)


def local_network_only() -> None:
    """A replay reaches nothing but the bench's InfluxDB: any other connection fails loudly."""
    connect = socket.socket.connect

    def guarded(sock: socket.socket, address: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise ConnectionRefusedError(f"the bench reaches no real service ({host})")
        return connect(sock, address)

    socket.socket.connect = guarded  # type: ignore[method-assign]


def create_database(influx: str, db: str) -> None:
    requests.post(f"http://{influx}/query", params={"q": f'CREATE DATABASE "{db}"'}, timeout=10).raise_for_status()


def configure(influx: str, db: str, extra_env: dict[str, str]) -> None:
    host, port = influx.split(":")
    os.environ.update({
        "INFLUXDB_HOST": host,
        "INFLUXDB_PORT": port,
        "INFLUXDB_USERNAME": "bench",
        "INFLUXDB_PASSWORD": "bench",
        "INFLUXDB_DATABASE": db,
        "FETCH_SELECTION": FETCH_SELECTION,
        "ENRICH_SURFACE_VALHALLA": "True",
        "VALHALLA_URL": "http://valhalla:8002",
        # The fixtures were moved far from the real map: the whole world is the bench's map.
        "VALHALLA_MAP_BBOX": "-180,-90,180,90",
        # A bench cycle follows the previous one at once: a failed enrichment is retried at once.
        "ENRICH_RETRY_AFTER_S": "0",
        "RATE_LIMIT_CALLS_SECONDS": "0",
        "USER_TIMEZONE": "Europe/Paris",
        "LOG_LEVEL": "WARNING",
    })
    os.environ.update(extra_env)


def replay_garmin(recording: Recording, faults: Faults) -> Any:
    from garminconnect import Garmin

    garmin = Garmin()
    garmin.display_name = recording.meta.get("display_name", "athlete")
    garmin.full_name = "Athlete"
    garmin.unit_system = "metric"
    garmin.client._api_session = ReplaySession(recording, faults)
    garmin.client.get_api_headers = lambda: {}
    garmin.retry_attempts = 0
    return garmin


def live_garmin(recording: Recording, tokens: Path) -> Any:
    from garminconnect import Garmin

    if not (tokens / "garmin_tokens.json").exists():
        raise SystemExit(f"No token set in {tokens}: the recorder never logs in.")
    garmin = Garmin()  # no credentials: the library cannot fall back to a login
    garmin.login(str(tokens))
    session = garmin.client._api_session
    garmin.client._api_session = RecordingSession(session, recording, garmin.client._connectapi)
    recording.write_meta({"display_name": garmin.display_name})
    return garmin


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--influx", required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--scenario", type=Path, required=True)
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--tokens", type=Path)
    parser.add_argument("--valhalla", default="http://192.168.1.59:8002")
    parser.add_argument("--env", action="append", default=[], help="KEY=VALUE for the fetcher")
    args = parser.parse_args(argv)

    scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
    extra_env = dict(item.split("=", 1) for item in args.env)
    recording = Recording(args.fixtures)
    create_database(args.influx, args.db)
    configure(args.influx, args.db, extra_env)
    if args.record:
        os.environ["VALHALLA_URL"] = args.valhalla

    faults = Faults()
    if args.record:
        http: Any = RecordingHTTP(recording)
    else:
        http = ReplayHTTP(recording, faults)
        local_network_only()
    http.install()
    time.sleep = lambda seconds: None  # the fetcher paces itself for Garmin; the bench needn't

    sys.path.insert(0, str(args.source.resolve() / "src"))
    fetcher = importlib.import_module("garmin_grafana.garmin_fetch")
    fetcher.garmin_obj = live_garmin(recording, args.tokens) if args.record else replay_garmin(recording, faults)

    for cycle in scenario["cycles"]:
        wanted = cycle.get("faults", {})
        faults.services = set(wanted.get("services", []))
        faults.hidden_activities = set(wanted.get("hidden_activities", []))
        fetcher.fetch_write_bulk(cycle["start"], cycle["end"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
