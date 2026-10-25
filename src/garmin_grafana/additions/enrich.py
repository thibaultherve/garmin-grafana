"""The enrichments of an outing — weather and terrain — run from what InfluxDB already holds.

Each fetch cycle ends with `catch_up`: it lists the activities that have a GPS trace in
`ActivityGPS` but no `ActivityWeather` or no `ActivitySurface` yet, and completes them. The
activity fetched a minute earlier is one of them, so there is one path, whether the enrichment
runs right after the fetch or a week later because Valhalla was down.

An enrichment writes all of its points or none, after deleting the activity's previous ones. When
it cannot complete, it leaves an `EnrichmentStatus` point on the activity:
- `failed` (the service did not answer): tried again on the next cycles, `MAX_ATTEMPTS` times;
- `out_of_map`, `unmatched`, `excluded`, `too_short`, `no_trace`: never tried again, because
  nothing would change the answer.
A later success deletes the marker.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Callable

from garmin_grafana.additions import terrain, weather
from garmin_grafana.additions.points import point, purge, selector_sport, selector_start

STATUS = "EnrichmentStatus"
WEATHER = "weather"
SURFACE = "surface"
MAX_ATTEMPTS = 10
#: Enough for a day of outings plus a backlog, without one cycle running for an hour.
MAX_PER_CYCLE = 25
RETRIED = {"failed"}

Writer = Callable[[list[dict[str, Any]]], None]


def _enabled() -> set[str]:
    out = set()
    if "weather" in os.getenv("FETCH_SELECTION", ""):
        out.add(WEATHER)
    if os.getenv("ENRICH_SURFACE_VALHALLA") in ("True", "true", "TRUE", "t", "T", "yes", "Yes", "YES", "1"):
        out.add(SURFACE)
    return out


def _rows(client: Any, query: str) -> list[dict[str, Any]]:
    return list(client.query(query).get_points())


def _selectors(client: Any, measurement: str) -> set[str]:
    rows = _rows(client, f'SHOW TAG VALUES FROM "{measurement}" WITH KEY = "ActivitySelector"')
    return {row["value"] for row in rows}


def _statuses(client: Any) -> dict[tuple[str, str], dict[str, Any]]:
    out = {}
    for series_key, rows in client.query(f'SELECT * FROM "{STATUS}" GROUP BY "ActivitySelector", "Enrichment"').items():
        tags = series_key[1] or {}
        for row in rows:
            out[(tags.get("ActivitySelector"), tags.get("Enrichment"))] = row
    return out


def _trace(client: Any, selector: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The device tag and the positioned samples of an activity, in recording order."""
    result = client.query(
        f'SELECT "Latitude", "Longitude", "Altitude", "Activity_ID" FROM "ActivityGPS" '
        f"WHERE \"ActivitySelector\" = '{selector}' GROUP BY \"Device\", \"ActivityID\" ORDER BY time ASC")
    for (_, tags), rows in result.items():
        samples = [row for row in rows if row.get("Latitude") is not None and row.get("Longitude") is not None]
        if samples:
            return tags or {}, samples
    return {}, []


def _duration(client: Any, selector: str) -> float:
    rows = _rows(client, f'SELECT "elapsedDuration" FROM "ActivitySummary" '
                         f"WHERE \"ActivitySelector\" = '{selector}' AND \"elapsedDuration\" > 0 LIMIT 1")
    return float(rows[0]["elapsedDuration"]) if rows else 0.0


def _mark(write: Writer, selector: str, enrichment: str, status: str, attempts: int, detail: str,
          tags: dict[str, Any]) -> None:
    write([point(STATUS, selector_start(selector), {**tags, "ActivitySelector": selector, "Enrichment": enrichment},
                 {"status": status, "attempts": attempts, "detail": detail[:200]})])


def _clear(client: Any, selector: str, enrichment: str) -> None:
    client.query(f"DELETE FROM \"{STATUS}\" WHERE \"ActivitySelector\" = '{selector}' "
                 f"AND \"Enrichment\" = '{enrichment}'", method="POST")


def _due(status: dict[str, Any] | None) -> bool:
    if status is None:
        return True
    return status.get("status") in RETRIED and int(status.get("attempts") or 0) < MAX_ATTEMPTS


def catch_up(client: Any, write: Writer, base_tags: dict[str, Any]) -> None:
    """Complete every activity that has a trace and lacks an enrichment, newest first."""
    enabled = _enabled()
    if not enabled:
        return
    traced = _selectors(client, "ActivityGPS")
    statuses = _statuses(client)
    todo: list[tuple[str, str]] = []
    if WEATHER in enabled:
        todo += [(s, WEATHER) for s in traced - _selectors(client, "ActivityWeather")]
    if SURFACE in enabled:
        todo += [(s, SURFACE) for s in traced - _selectors(client, "ActivitySurface")]
    todo = [(s, kind) for s, kind in sorted(todo, reverse=True) if _due(statuses.get((s, kind)))]
    for selector, kind in todo[:MAX_PER_CYCLE]:
        attempts = int((statuses.get((selector, kind)) or {}).get("attempts") or 0) + 1
        try:
            if kind == WEATHER:
                _weather(client, write, selector, base_tags, attempts)
            else:
                _surface(client, write, selector, base_tags, attempts)
        except Exception as err:  # one activity must never stop the others, nor the fetcher
            logging.warning(f"Enrichment {kind} of {selector} failed: {err}")
            _mark(write, selector, kind, "failed", attempts, str(err), base_tags)


def _weather(client: Any, write: Writer, selector: str, base_tags: dict[str, Any], attempts: int) -> None:
    device_tags, samples = _trace(client, selector)
    tags = {**base_tags, "Device": device_tags.get("Device", base_tags.get("Device"))}
    if not samples:
        _mark(write, selector, WEATHER, "no_trace", attempts, "no positioned sample", tags)
        return
    outing = weather.Outing(selector, selector_start(selector), samples[0]["Latitude"], samples[0]["Longitude"],
                            _duration(client, selector), tags)
    try:
        weather_point = weather.weather_point(outing)
    except weather.WeatherUnavailable as err:
        _mark(write, selector, WEATHER, "failed", attempts, str(err), tags)
        return
    purge(client, ["ActivityWeather"], selector)
    write([weather_point])
    _clear(client, selector, WEATHER)
    logging.info(f"Weather: {selector} -> {weather_point['fields'].get('temperature_c', '?')} °C at the start")


def _surface(client: Any, write: Writer, selector: str, base_tags: dict[str, Any], attempts: int) -> None:
    device_tags, samples = _trace(client, selector)
    tags = {**base_tags, "Device": device_tags.get("Device", base_tags.get("Device"))}
    sport = selector_sport(selector)
    if not terrain.wanted(sport):
        _mark(write, selector, SURFACE, "excluded", attempts, f"sport {sport}", tags)
        return
    if not samples:
        _mark(write, selector, SURFACE, "no_trace", attempts, "no positioned sample", tags)
        return
    trace = terrain.Trace(selector, selector_start(selector), samples[0].get("Activity_ID"), sport,
                          [(s["Latitude"], s["Longitude"], s.get("Altitude")) for s in samples], tags)
    if not terrain.long_enough(trace):
        _mark(write, selector, SURFACE, "too_short", attempts, "", tags)
        return
    points = terrain.grade_points(trace)
    status, detail = None, ""
    try:
        points += terrain.surface_points(trace, terrain.match(trace))
    except terrain.OutOfMap as err:
        status, detail = "out_of_map", str(err)
    except terrain.Unmatched as err:
        status, detail = "unmatched", str(err)
    except terrain.ValhallaUnavailable as err:
        status, detail = "failed", str(err)
    purge(client, terrain.MEASUREMENTS, selector)
    write(points)
    if status:
        _mark(write, selector, SURFACE, status, attempts, detail, tags)
        logging.warning(f"Surface of {selector}: {status} ({detail})")
    else:
        _clear(client, selector, SURFACE)
        logging.info(f"Surface of {selector}: {len(points)} points")
