"""A connection that can only read: anything but `SHOW` and `SELECT` is refused before it is sent."""

from __future__ import annotations

import argparse
import os
from typing import Any

from influxdb import InfluxDBClient


class WriteRefused(RuntimeError):
    pass


class ReadOnly:
    def __init__(self, client: InfluxDBClient) -> None:
        self._client = client

    def query(self, q: str) -> Any:
        if q.lstrip().split(None, 1)[0].upper() not in ("SHOW", "SELECT") or " INTO " in q.upper():
            raise WriteRefused(q)
        return self._client.query(q)

    def rows(self, q: str) -> list[dict[str, Any]]:
        return list(self.query(q).get_points())


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", default=os.getenv("INFLUXDB_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=int(os.getenv("INFLUXDB_PORT", "8086")))
    parser.add_argument("--user", default=os.getenv("INFLUXDB_USERNAME", ""))
    parser.add_argument("--password", default=os.getenv("INFLUXDB_PASSWORD", ""))
    parser.add_argument("--db", default=os.getenv("INFLUXDB_DATABASE", "GarminStats"))


def connect(args: argparse.Namespace) -> ReadOnly:
    client = InfluxDBClient(host=args.host, port=args.port, username=args.user or None,
                            password=args.password or None, database=args.db, timeout=120)
    return ReadOnly(client)
