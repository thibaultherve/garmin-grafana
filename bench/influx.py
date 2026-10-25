"""A throwaway InfluxDB 1.11, the version the NAS runs, started in Docker for one test session."""

from __future__ import annotations

import socket
import subprocess
import time
import uuid

import requests

IMAGE = "influxdb:1.11.8"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Influx:
    def __init__(self) -> None:
        self.name = f"garmin-bench-{uuid.uuid4().hex[:8]}"
        self.port = _free_port()
        self.address = f"localhost:{self.port}"

    def start(self) -> "Influx":
        subprocess.run(
            ["docker", "run", "-d", "--rm", "--name", self.name, "-p", f"{self.port}:8086",
             "-e", "INFLUXDB_REPORTING_DISABLED=true", "-e", "INFLUXDB_DATA_QUERY_LOG_ENABLED=false",
             IMAGE],
            check=True, capture_output=True,
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if requests.get(f"http://{self.address}/ping", timeout=1).status_code == 204:
                    return self
            except requests.RequestException:
                pass
            time.sleep(0.3)
        self.stop()
        raise RuntimeError("InfluxDB did not start within 30 s")

    def stop(self) -> None:
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)

    def query(self, db: str, q: str, *, method: str = "GET") -> list[dict]:
        response = requests.request(method, f"http://{self.address}/query",
                                    params={"db": db, "q": q, "epoch": "ns"}, timeout=60)
        response.raise_for_status()
        results = response.json()["results"]
        for result in results:
            if "error" in result:
                raise RuntimeError(result["error"])
        return results

    def __enter__(self) -> "Influx":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()
