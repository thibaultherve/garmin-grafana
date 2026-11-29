"""The athlete's evaluation of an outing, merged into its summary, and caught up when it is missing."""

from __future__ import annotations

import json

from bench.replay import Recording
from conftest import DAY_STRUCTURED, DAY_TWO_GPS, FIXTURES, RUN_ID, WALK_ID, count, cycle, rows, run

STRUCTURED_ID = 1000000005
EVALUATION = '"directWorkoutFeel", "directWorkoutRpe", "directWorkoutComplianceScore"'


def _evaluations(influx, db):
    # `activityType` keeps a row for an outing with no evaluation, even before any field exists
    return {int(r["ActivityID"]): (r.get("directWorkoutFeel"), r.get("directWorkoutRpe"),
                                   r.get("directWorkoutComplianceScore"))
            for r in rows(influx, db, f"SELECT \"activityType\", {EVALUATION} FROM \"ActivitySummary\" "
                                      "WHERE \"activityType\" != 'No Activity' GROUP BY \"ActivityID\"")}


def _keep(fixtures, change):
    """Rewrite the walk's own activity answer, and only it: its sub-paths share the prefix."""
    recording = Recording(fixtures)
    path = f"/activity-service/activity/{WALK_ID}"
    recording.write_lines("garmin.jsonl", [e for e in (change(e) if e["path"] == path else e
                                                       for e in recording.lines("garmin.jsonl")) if e])


def _unanswered(exchange):
    return {**exchange, "body": json.dumps({"activityId": WALK_ID, "summaryDTO": {}})}


def _marks(influx, db):
    return [(r["status"], r["attempts"]) for r in
            rows(influx, db, 'SELECT "status", "attempts" FROM "EnrichmentStatus" WHERE "Enrichment" = \'evaluation\'')]


def test_the_evaluation_is_merged_into_the_summary_garmin_wrote(influx, db, tmp_path):
    run(influx, db, [cycle(DAY_STRUCTURED)], tmp=tmp_path)

    assert _evaluations(influx, db)[STRUCTURED_ID] == (50, 80, 92)
    # merged into upstream's point: one summary per outing, not a second one beside it
    assert count(influx, db, f"SELECT count(\"activityType\") FROM \"ActivitySummary\" "
                             f"WHERE \"ActivityID\" = '{STRUCTURED_ID}' AND \"activityType\" != 'No Activity'") == 1


def test_a_refetch_of_the_day_keeps_the_evaluation(influx, db, tmp_path):
    run(influx, db, [cycle(DAY_TWO_GPS), cycle(DAY_TWO_GPS)], tmp=tmp_path)

    assert _evaluations(influx, db) == {RUN_ID: (75, 60, None), WALK_ID: (100, 20, None)}


def test_an_old_outing_without_answers_is_marked_and_never_asked_again(influx, db, fixtures_copy, tmp_path):
    _keep(fixtures_copy, _unanswered)

    run(influx, db, [cycle(DAY_TWO_GPS), cycle(DAY_TWO_GPS)], fixtures=fixtures_copy, tmp=tmp_path)

    assert _marks(influx, db) == [("unanswered", 1)]
    assert _evaluations(influx, db)[WALK_ID] == (None, None, None)


def test_a_recent_outing_without_answers_is_asked_again(influx, db, fixtures_copy, tmp_path):
    _keep(fixtures_copy, _unanswered)
    recent = {"EVALUATION_ANSWER_WINDOW_S": str(100 * 365 * 86400)}

    run(influx, db, [cycle(DAY_TWO_GPS), cycle(DAY_TWO_GPS)], fixtures=fixtures_copy, env=recent, tmp=tmp_path)

    assert _marks(influx, db) == [("awaiting", 2)]


def test_a_refusal_from_garmin_stops_the_evaluations_and_is_completed_later(influx, db, fixtures_copy, tmp_path):
    _keep(fixtures_copy, lambda exchange: {**exchange, "status": 429, "body": "{}"})

    run(influx, db, [cycle(DAY_TWO_GPS)], fixtures=fixtures_copy, tmp=tmp_path)

    # newest first: the walk is refused, and the run, asked after it, is not asked at all
    assert _marks(influx, db) == [("failed", 1)]
    assert _evaluations(influx, db) == {RUN_ID: (None, None, None), WALK_ID: (None, None, None)}

    run(influx, db, [cycle(DAY_TWO_GPS)], fixtures=FIXTURES, tmp=tmp_path)

    assert _marks(influx, db) == []
    assert _evaluations(influx, db) == {RUN_ID: (75, 60, None), WALK_ID: (100, 20, None)}
