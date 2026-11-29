"""The athlete's own evaluation of an outing — feel and RPE — and Garmin's compliance score.

Garmin keeps the three on the activity itself (`summaryDTO`), not in the day's activity list that
upstream reads, so each outing costs one call. They are added to the outing's `ActivitySummary`
point: same tags, same time, so InfluxDB merges them into the point upstream wrote, and a refetch
of the day, which writes that point again without them, keeps them.

Run by `enrich.catch_up`, like the weather: the outing fetched a minute ago and one of years ago
take the same path, which is also how the history gets filled.
"""

from __future__ import annotations

import os
import time
from typing import Any

from garminconnect import (GarminConnectAuthenticationError, GarminConnectConnectionError,
                           GarminConnectNotFoundError, GarminConnectTooManyRequestsError)

from garmin_grafana.additions.points import measured, point, selector_start

MEASUREMENT = "ActivitySummary"
#: Garmin's names, kept: Skopia reads them under these names.
FIELDS = ("directWorkoutFeel", "directWorkoutRpe", "directWorkoutComplianceScore")
#: An outing this recent may still get its answers: the athlete can fill them in on the phone
#: after the watch synced. Past it, an outing with none is never asked about again.
ANSWER_WINDOW_S = float(os.getenv("EVALUATION_ANSWER_WINDOW_S", str(3 * 86400)))


class Refused(Exception):
    """Garmin did not answer the account: asking again in the same cycle is what locks a token."""


class Unanswered(Exception):
    """Garmin answered, and the outing holds no evaluation."""

    def __init__(self, final: bool) -> None:
        super().__init__("no feel, RPE or compliance on the activity")
        self.final = final


def pending(client: Any) -> dict[str, dict[str, Any]]:
    """The outings whose summary holds none of the three fields, with the tags of that point."""
    result = client.query(
        'SELECT "activityType", ' + ", ".join(f'"{f}"' for f in FIELDS) + ' FROM "ActivitySummary" '
        "WHERE \"activityType\" != 'No Activity' GROUP BY *")
    out: dict[str, dict[str, Any]] = {}
    for (_, tags), rows in result.items():
        tags = dict(tags or {})
        for row in rows:
            if all(row.get(f) is None for f in FIELDS) and tags.get("ActivitySelector"):
                out[tags["ActivitySelector"]] = {"tags": tags, "time": row["time"]}
    return out


def fields(activity: Any) -> dict[str, Any]:
    summary = (activity or {}).get("summaryDTO") if isinstance(activity, dict) else None
    summary = summary if isinstance(summary, dict) else {}
    return {name: measured(summary.get(name), int) for name in FIELDS}


def evaluation_point(garmin: Any, selector: str, summary: dict[str, Any]) -> dict[str, Any]:
    """The fields to merge into the summary, `Unanswered` when Garmin holds none, `Refused` when
    the account did not answer."""
    try:
        activity = garmin.get_activity(summary["tags"]["ActivityID"])
    except GarminConnectNotFoundError as err:  # deleted on Garmin: nothing will ever be there
        raise Unanswered(final=True) from err
    except (GarminConnectTooManyRequestsError, GarminConnectAuthenticationError,
            GarminConnectConnectionError) as err:
        raise Refused(str(err)) from err
    values = fields(activity)
    if all(v is None for v in values.values()):
        age = time.time() - selector_start(selector).timestamp()
        raise Unanswered(final=age > ANSWER_WINDOW_S)
    return point(MEASUREMENT, summary["time"], summary["tags"], values)
