"""The pieces every addition builds its points from."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

SELECTOR_FORMAT = "%Y%m%dT%H%M%SUTC-"


def selector(start: datetime, activity_type: str) -> str:
    """The `ActivitySelector` tag, as upstream builds it: the start in UTC, then the sport."""
    return start.strftime(SELECTOR_FORMAT) + activity_type


def selector_start(value: str) -> datetime:
    return datetime.strptime(value.split("-", 1)[0] + "-", SELECTOR_FORMAT).replace(tzinfo=timezone.utc)


def selector_sport(value: str) -> str:
    return value.split("-", 1)[1]


def point(measurement: str, time: datetime | str, tags: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """A point, without the fields that hold no value: InfluxDB stores no null."""
    return {
        "measurement": measurement,
        "time": time.isoformat() if isinstance(time, datetime) else time,
        "tags": dict(tags),
        "fields": {k: v for k, v in fields.items() if v is not None},
    }


def measured(value: Any, cast: type = float) -> Any:
    """A Garmin measurement, or `None` for a missing value and for Garmin's negative "no
    measurement" codes (−1, −2…), which are never real values in these fields."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = cast(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def purge(client: Any, measurements: Iterable[str], activity_selector: str) -> None:
    """Delete an activity's series before they are rewritten, whatever their other tags.

    The `Device` tag follows the watch last synced, so a refetch after a change of device writes
    a second series next to the first one instead of replacing it.
    """
    for measurement in measurements:
        client.query(f"DELETE FROM \"{measurement}\" WHERE \"ActivitySelector\" = '{quote(activity_selector)}'",
                     method="POST")


def quote(value: str) -> str:
    """A value for an InfluxQL string literal."""
    return value.replace("\\", "\\\\").replace("'", "\\'")
