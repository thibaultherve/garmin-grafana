"""A workout with a repeat: every execution of a step is its own point.

The recorded outings hold no repeat, so these laps are built here, as the FIT reader returns them.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from garmin_grafana.additions import workout

START = datetime(2024, 1, 10, 8, 0, 0, tzinfo=timezone.utc)
TAGS = {"Device": "Forerunner 955", "Database_Name": "t", "ActivityID": 1, "ActivitySelector": "s"}


def lap(step: int, at_min: int, minutes: int) -> dict:
    # fitparse returns naive UTC datetimes
    return {"start_time": (START + timedelta(minutes=at_min)).replace(tzinfo=None), "total_elapsed_time": minutes * 60.0, "wkt_step_index": step}


def test_a_repeated_step_writes_one_point_per_execution():
    steps = [
        {"message_index": 0, "intensity": "warmup", "target_type": "open"},
        {"message_index": 1, "intensity": "active", "target_type": "heart_rate",
         "custom_target_heart_rate_low": 160, "custom_target_heart_rate_high": 170},
        {"message_index": 2, "intensity": "recovery", "target_type": "open"},
        {"message_index": 3, "duration_type": "repeat_until_steps_cmplt"},  # the controller: never run
    ]
    laps = [lap(0, 0, 10), lap(1, 10, 12), lap(2, 22, 3), lap(1, 25, 12), lap(2, 37, 3), lap(1, 40, 12)]
    records = [{"timestamp": (START + timedelta(seconds=s)).replace(tzinfo=None), "heart_rate": 150} for s in range(0, 52 * 60, 60)]

    points = workout.points(START, "running", 1, laps, records, steps, TAGS)
    steps_written = [(p["time"], p["fields"]["StepIndex"], p["fields"]["StepActualDurationS"])
                     for p in points if p["measurement"] == "WorkoutStep"]

    assert steps_written == [
        ((START + timedelta(minutes=0)).isoformat(), 0, 600.0),
        ((START + timedelta(minutes=10)).isoformat(), 1, 720.0),
        ((START + timedelta(minutes=22)).isoformat(), 2, 180.0),
        ((START + timedelta(minutes=25)).isoformat(), 1, 720.0),
        ((START + timedelta(minutes=37)).isoformat(), 2, 180.0),
        ((START + timedelta(minutes=40)).isoformat(), 1, 720.0),
    ]
    assert len({p["time"] for p in points if p["measurement"] == "WorkoutStep"}) == 6


def test_an_auto_lap_inside_a_step_does_not_split_it():
    steps = [{"message_index": 0, "intensity": "warmup", "target_type": "open"}]
    laps = [lap(0, 0, 12), lap(0, 12, 8)]

    points = workout.points(START, "running", 1, laps, [], steps, TAGS)

    assert [(p["fields"]["StepIndex"], p["fields"]["StepActualDurationS"]) for p in points] == [(0, 1200.0)]
