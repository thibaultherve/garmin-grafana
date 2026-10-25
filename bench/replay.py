"""Recorded exchanges with Garmin, Open-Meteo and Valhalla, written once and replayed in tests.

Garmin is recorded under the library: every call `garminconnect` makes ends in one
`session.request(method, url, ...)`, so replacing that session replays any method, from any
version of the fetcher, without knowing which methods exist. Open-Meteo and Valhalla are reached
through `requests.get` / `requests.post`, which are replaced the same way.

A recording is a folder:
    garmin.jsonl     one exchange per line: method, path, params, status, content type, body
    http.jsonl       the same for Open-Meteo and Valhalla, with the JSON body sent
    files/           binary bodies (FIT archives), named by their index
    meta.json        what the replay needs to stand in for a login: the display name
"""

from __future__ import annotations

import base64
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

OPEN_METEO = "open-meteo"
VALHALLA = "valhalla"


def _service(url: str) -> str:
    return OPEN_METEO if "open-meteo" in url else VALHALLA


def _response(status: int, body: bytes, content_type: str, url: str) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body
    response.headers["Content-Type"] = content_type
    response.url = url
    response.encoding = "utf-8"
    return response


def _params(params: Any) -> dict[str, str]:
    return {str(k): str(v) for k, v in sorted((params or {}).items())}


class Recording:
    """A recording folder, read or written."""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

    @property
    def meta(self) -> dict[str, Any]:
        path = self.folder / "meta.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def write_meta(self, meta: dict[str, Any]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    def lines(self, name: str) -> list[dict[str, Any]]:
        path = self.folder / name
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    def write_lines(self, name: str, exchanges: list[dict[str, Any]]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        text = "".join(json.dumps(e, sort_keys=True, ensure_ascii=False) + "\n" for e in exchanges)
        (self.folder / name).write_text(text, encoding="utf-8")

    def body(self, exchange: dict[str, Any]) -> bytes:
        if "file" in exchange:
            return (self.folder / "files" / exchange["file"]).read_bytes()
        if "body_b64" in exchange:
            return base64.b64decode(exchange["body_b64"])
        return exchange.get("body", "").encode("utf-8")

    def store_body(self, exchange: dict[str, Any], body: bytes, content_type: str) -> None:
        """Text bodies stay inline, so a recording can be read and anonymised as JSON."""
        exchange.pop("body", None)
        exchange.pop("body_b64", None)
        exchange.pop("file", None)
        if "json" in content_type or "text" in content_type:
            exchange["body"] = body.decode("utf-8")
            return
        files = self.folder / "files"
        files.mkdir(parents=True, exist_ok=True)
        name = f"{len(list(files.iterdir())):04d}.bin"
        (files / name).write_bytes(body)
        exchange["file"] = name


# --- recording ---------------------------------------------------------------------------------


class RecordingSession:
    """Stands in front of `garminconnect`'s HTTP session and writes down every exchange."""

    def __init__(self, inner: Any, recording: Recording, base_url: str) -> None:
        self.inner = inner
        self.recording = recording
        self.base_url = base_url.rstrip("/")
        self.exchanges: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        response = self.inner.request(method, url, **kwargs)
        exchange = {
            "method": method,
            "path": url[len(self.base_url):] if url.startswith(self.base_url) else url,
            "params": _params(kwargs.get("params")),
            "status": response.status_code,
            "content_type": response.headers.get("Content-Type", ""),
        }
        self.recording.store_body(exchange, response.content, exchange["content_type"])
        self.exchanges.append(exchange)
        self.recording.write_lines("garmin.jsonl", self.exchanges)
        return response

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


class RecordingHTTP:
    """Replaces `requests.get` / `requests.post` and writes down every exchange."""

    def __init__(self, recording: Recording) -> None:
        self.recording = recording
        self.exchanges: list[dict[str, Any]] = []
        self._get, self._post = requests.get, requests.post

    def install(self) -> None:
        requests.get = self.get
        requests.post = self.post

    def get(self, url: str, params: Any = None, **kwargs: Any) -> requests.Response:
        return self._keep("GET", url, self._get(url, params=params, **kwargs), params=params)

    def post(self, url: str, json: Any = None, **kwargs: Any) -> requests.Response:
        return self._keep("POST", url, self._post(url, json=json, **kwargs), body=json)

    def _keep(self, method: str, url: str, response: requests.Response, *, params: Any = None,
              body: Any = None) -> requests.Response:
        exchange = {
            "method": method,
            "url": url,
            "service": _service(url),
            "params": _params(params),
            "json": body,
            "status": response.status_code,
            "content_type": response.headers.get("Content-Type", "application/json"),
        }
        self.recording.store_body(exchange, response.content, "application/json")
        self.exchanges.append(exchange)
        self.recording.write_lines("http.jsonl", self.exchanges)
        return response


# --- replay ------------------------------------------------------------------------------------


class NotRecorded(LookupError):
    """The fetcher asked for something the recording does not hold."""


@dataclass
class Faults:
    """What the replay breaks on purpose, for one cycle."""

    services: set[str] = field(default_factory=set)
    hidden_activities: set[int] = field(default_factory=set)


class ReplaySession:
    """Answers `garminconnect`'s HTTP session from a recording."""

    def __init__(self, recording: Recording, faults: Faults) -> None:
        self.recording = recording
        self.faults = faults
        self.base_url = "https://connectapi.garmin.com"
        self.calls: list[str] = []
        self.index: dict[tuple[str, str, str], dict[str, Any]] = {}
        for exchange in recording.lines("garmin.jsonl"):
            key = (exchange["method"], exchange["path"], json.dumps(exchange["params"]))
            self.index[key] = exchange

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        parts = urlsplit(url)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        key = (method, path, json.dumps(_params(kwargs.get("params"))))
        self.calls.append(f"{method} {path} {key[2]}")
        exchange = self.index.get(key)
        if exchange is None:
            raise NotRecorded(f"{method} {path} {key[2]}")
        body = self.recording.body(exchange)
        if self.faults.hidden_activities and "activitylist-service" in path:
            items = [a for a in json.loads(body) if a.get("activityId") not in self.faults.hidden_activities]
            body = json.dumps(items).encode("utf-8")
        return _response(exchange["status"], body, exchange["content_type"], url)

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(name)


class ReplayHTTP:
    """Answers `requests.get` / `requests.post` for Open-Meteo and Valhalla from a recording.

    Coordinates went through anonymisation and rounding, so a request is matched loosely: an
    Open-Meteo call by its dates and its position to 0.01°, a Valhalla call by the number of points
    of its trace and its first point, nearest wins.
    """

    def __init__(self, recording: Recording, faults: Faults) -> None:
        self.recording = recording
        self.faults = faults
        self.exchanges = recording.lines("http.jsonl")
        self.calls: list[dict[str, Any]] = []

    def install(self) -> None:
        requests.get = self.get
        requests.post = self.post

    def get(self, url: str, params: Any = None, **kwargs: Any) -> requests.Response:
        return self._answer("GET", url, params=_params(params))

    def post(self, url: str, json: Any = None, **kwargs: Any) -> requests.Response:
        return self._answer("POST", url, body=json)

    def _answer(self, method: str, url: str, *, params: dict[str, str] | None = None,
                body: Any = None) -> requests.Response:
        service = _service(url)
        self.calls.append({"service": service, "params": params, "json": body})
        if service in self.faults.services:
            raise requests.exceptions.ConnectionError(f"{service} is down (bench fault)")
        candidates = [e for e in self.exchanges if e["service"] == service and e["method"] == method]
        best = min(candidates, key=lambda e: _distance(service, e, params, body), default=None)
        if best is None or _distance(service, best, params, body) > 0.02:
            raise NotRecorded(f"{service} {params or ''} {_first_point(body)}")
        return _response(best["status"], self.recording.body(best), best["content_type"], url)


def _first_point(body: Any) -> tuple[float, float] | None:
    shape = (body or {}).get("shape") or []
    return (shape[0]["lat"], shape[0]["lon"]) if shape else None


def _distance(service: str, exchange: dict[str, Any], params: dict[str, str] | None, body: Any) -> float:
    if service == OPEN_METEO:
        recorded = exchange["params"]
        asked = params or {}
        if (recorded.get("start_date"), recorded.get("end_date")) != (asked.get("start_date"), asked.get("end_date")):
            return math.inf
        return max(abs(float(recorded["latitude"]) - float(asked["latitude"])),
                   abs(float(recorded["longitude"]) - float(asked["longitude"])))
    recorded_shape = (exchange.get("json") or {}).get("shape") or []
    asked_shape = (body or {}).get("shape") or []
    # Float rounding after anonymisation can move one downsampled point across the 15 m step.
    if abs(len(recorded_shape) - len(asked_shape)) > 2 or not asked_shape:
        return math.inf
    return max(abs(recorded_shape[0]["lat"] - asked_shape[0]["lat"]),
               abs(recorded_shape[0]["lon"] - asked_shape[0]["lon"]))
