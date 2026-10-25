"""The enrichments of an outing — weather and terrain — run from what InfluxDB already holds.

Each fetch cycle ends with `catch_up`: it completes the activities that have a GPS trace but no
`ActivityWeather` or no `ActivitySurface` yet. The activity fetched a minute earlier is one of
them, so there is one path, whether the enrichment runs right after the fetch or a week later
because Valhalla was down.

⚠️ Each enrichment is filed under the selector its readers look it up by, and the two differ when
the watch's first record comes a few seconds after Garmin's start time:
- the weather under `ActivitySummary`'s selector (Garmin's `startTimeGMT`);
- the terrain under `ActivityGPS`'s selector (the first FIT record).

An enrichment writes all of its points or none, after deleting the activity's previous ones. When
it cannot complete, it leaves an `EnrichmentStatus` point on the activity:
- `failed` (a service did not answer, or the write was refused): tried again on later cycles,
  waiting longer each time, `MAX_ATTEMPTS` times in all — about eleven days;
- `out_of_map`, `unmatched`, `excluded`, `too_short`, `no_trace`: final, because sending the
  same trace again would get the same answer.
A later success deletes the marker.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any

from garmin_grafana.additions import terrain, weather
from garmin_grafana.additions.points import point, purge, quote, selector_sport, selector_start

STATUS = "EnrichmentStatus"
WEATHER = "weather"
SURFACE = "surface"
MAX_ATTEMPTS = 15
#: The first retry waits this long, each next one twice as long, never more than a day.
RETRY_AFTER_S = int(os.getenv("ENRICH_RETRY_AFTER_S", "3600"))
MAX_WAIT_S = 86400
#: Enough for a day of outings plus a backlog, without one cycle running for an hour.
MAX_PER_CYCLE = 25
FINAL = {"out_of_map", "unmatched", "excluded", "too_short", "no_trace"}
WRITE_CHUNK = 20000


class Incomplete(Exception):
    """The enrichment cannot complete now; `status` says whether it ever will."""

    def __init__(self, status: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status


@dataclass(frozen=True)
class Summary:
    selector: str
    activity_id: str
    device: str
    duration_s: float


def _enabled() -> set[str]:
    out = set()
    if "weather" in os.getenv("FETCH_SELECTION", ""):
        out.add(WEATHER)
    if os.getenv("ENRICH_SURFACE_VALHALLA") in ("True", "true", "TRUE", "t", "T", "yes", "Yes", "YES", "1"):
        out.add(SURFACE)
    return out


def _write(client: Any, points: list[dict[str, Any]]) -> None:
    """Write, and let a refusal raise: upstream's writer only logs it, and an enrichment must know."""
    for start in range(0, len(points), WRITE_CHUNK):
        client.write_points(points[start:start + WRITE_CHUNK])


def _tag_values(client: Any, measurement: str, key: str) -> set[str]:
    rows = client.query(f'SHOW TAG VALUES FROM "{measurement}" WITH KEY = "{key}"').get_points()
    return {row["value"] for row in rows}


def _summaries(client: Any) -> dict[str, Summary]:
    result = client.query('SELECT "elapsedDuration", "activityType" FROM "ActivitySummary" '
                          "WHERE \"activityType\" != 'No Activity' GROUP BY \"ActivitySelector\", \"ActivityID\", \"Device\"")
    out = {}
    for (_, tags), rows in result.items():
        tags = tags or {}
        for row in rows:
            out.setdefault(tags.get("ActivitySelector", ""), Summary(
                tags.get("ActivitySelector", ""), tags.get("ActivityID", ""), tags.get("Device", ""),
                float(row.get("elapsedDuration") or 0)))
    return out


def _statuses(client: Any) -> dict[tuple[str, str], dict[str, Any]]:
    out = {}
    for (_, tags), rows in client.query(f'SELECT * FROM "{STATUS}" GROUP BY "ActivitySelector", "Enrichment"').items():
        tags = tags or {}
        for row in rows:
            out[(tags.get("ActivitySelector"), tags.get("Enrichment"))] = row
    return out


def _due(status: dict[str, Any] | None, now: float) -> bool:
    if status is None:
        return True
    attempts = int(status.get("attempts") or 0)
    if status.get("status") in FINAL or attempts >= MAX_ATTEMPTS:
        return False
    wait = min(RETRY_AFTER_S * 2 ** max(attempts - 1, 0), MAX_WAIT_S)
    return now - int(status.get("last_attempt_s") or 0) >= wait


def _mark(client: Any, base_tags: dict[str, Any], selector: str, enrichment: str, status: str, attempts: int,
          detail: str) -> None:
    tags = {"Database_Name": base_tags.get("Database_Name"), "ActivitySelector": selector, "Enrichment": enrichment}
    _write(client, [point(STATUS, selector_start(selector), tags, {
        "status": status, "attempts": attempts, "detail": detail[:200], "last_attempt_s": int(time.time())})])


def _clear(client: Any, selector: str, enrichment: str) -> None:
    client.query(f"DELETE FROM \"{STATUS}\" WHERE \"ActivitySelector\" = '{quote(selector)}' "
                 f"AND \"Enrichment\" = '{enrichment}'", method="POST")


def catch_up(client: Any, base_tags: dict[str, Any]) -> None:
    """Complete every activity that has a trace and lacks an enrichment, newest first.

    Never raises: an enrichment is worth less than the cycle that fetched the day.
    """
    try:
        enabled = _enabled()
        if not enabled:
            return
        statuses, now = _statuses(client), time.time()
        todo: list[tuple[str, str]] = []
        summaries: dict[str, Summary] = {}
        if WEATHER in enabled:
            summaries = _summaries(client)
            traced_ids = _tag_values(client, "ActivityGPS", "ActivityID")
            done = _tag_values(client, "ActivityWeather", "ActivitySelector")
            todo += [(s, WEATHER) for s, summary in summaries.items() if summary.activity_id in traced_ids and s not in done]
        if SURFACE in enabled:
            traced = _tag_values(client, "ActivityGPS", "ActivitySelector")
            todo += [(s, SURFACE) for s in traced - _tag_values(client, "ActivitySurface", "ActivitySelector")]
        todo = [(s, kind) for s, kind in sorted(todo, reverse=True) if _due(statuses.get((s, kind)), now)]
    except Exception as err:
        logging.warning(f"Enrichment catch-up skipped: {err}")
        return
    for selector, kind in todo[:MAX_PER_CYCLE]:
        attempts = int((statuses.get((selector, kind)) or {}).get("attempts") or 0) + 1
        try:
            if kind == WEATHER:
                _weather(client, base_tags, summaries[selector])
            else:
                _surface(client, base_tags, selector)
            _clear(client, selector, kind)
        except Incomplete as err:
            _record(client, base_tags, selector, kind, err.status, attempts, str(err))
        except Exception as err:  # a service or a write: worth trying again later
            _record(client, base_tags, selector, kind, "failed", attempts, str(err))


def _record(client: Any, base_tags: dict[str, Any], selector: str, kind: str, status: str, attempts: int,
            detail: str) -> None:
    logging.warning(f"Enrichment {kind} of {selector}: {status} ({detail})")
    try:
        _mark(client, base_tags, selector, kind, status, attempts, detail)
    except Exception as err:
        logging.warning(f"Enrichment {kind} of {selector}: the marker could not be written ({err})")


def _weather(client: Any, base_tags: dict[str, Any], summary: Summary) -> None:
    rows = list(client.query(
        f'SELECT "Latitude", "Longitude" FROM "ActivityGPS" WHERE "ActivityID" = \'{quote(summary.activity_id)}\' '
        f'AND "Latitude" > -91 ORDER BY time ASC LIMIT 1').get_points())
    if not rows:
        raise Incomplete("no_trace", "no positioned sample")
    tags = {**base_tags, "Device": summary.device or base_tags.get("Device")}
    outing = weather.Outing(summary.selector, selector_start(summary.selector), rows[0]["Latitude"],
                            rows[0]["Longitude"], summary.duration_s, tags)
    weather_point = weather.weather_point(outing)
    purge(client, ["ActivityWeather"], summary.selector)
    _write(client, [weather_point])
    logging.info(f"Weather: {summary.selector} -> {weather_point['fields'].get('temperature_c', '?')} °C at the start")


def _surface(client: Any, base_tags: dict[str, Any], selector: str) -> None:
    sport = selector_sport(selector)
    if not terrain.wanted(sport):
        raise Incomplete("excluded", f"sport {sport}")
    result = client.query(
        f'SELECT "Latitude", "Longitude", "Altitude", "Activity_ID" FROM "ActivityGPS" '
        f"WHERE \"ActivitySelector\" = '{quote(selector)}' GROUP BY \"Device\" ORDER BY time ASC")
    device, samples = "", []
    for (_, tags), rows in result.items():
        samples = [r for r in rows if r.get("Latitude") is not None and r.get("Longitude") is not None]
        if samples:
            device = (tags or {}).get("Device", "")
            break
    if not samples:
        raise Incomplete("no_trace", "no positioned sample")
    trace = terrain.Trace(selector, selector_start(selector), samples[0].get("Activity_ID"), sport,
                          [(s["Latitude"], s["Longitude"], s.get("Altitude")) for s in samples],
                          {**base_tags, "Device": device or base_tags.get("Device")})
    if not terrain.long_enough(trace):
        raise Incomplete("too_short", "")
    points = terrain.grade_points(trace)
    incomplete = None
    try:
        points += terrain.surface_points(trace, terrain.match(trace))
    except terrain.OutOfMap as err:
        incomplete = Incomplete("out_of_map", str(err))
    except terrain.Unmatched as err:
        incomplete = Incomplete("unmatched", str(err))
    except terrain.ValhallaUnavailable as err:
        incomplete = Incomplete("failed", str(err))
    # The grade needs no map: it is written whatever Valhalla answered.
    purge(client, terrain.MEASUREMENTS, selector)
    _write(client, points)
    if incomplete:
        raise incomplete
    logging.info(f"Surface of {selector}: {len(points)} points")
