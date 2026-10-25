# Glossary

The words of this fork, and nothing else. Upstream's names (measurements, fields, tags) are kept
as they are and are not redefined here.

**Activity** — one recorded outing in Garmin Connect, known by its activity id. _Avoid_: workout
(a workout is the plan the watch followed), session.

**Selector** — the `ActivitySelector` tag: the activity's start in UTC and its sport,
`20240102T080446UTC-running`. It is how every activity measurement is joined.

**Cycle** — one call of `fetch_write_bulk`: the dates since the last sync are fetched, then the
enrichments catch up. The fetcher runs a cycle when the watch has synced since the last one.

**Addition** — something this fork writes that upstream does not: a measurement, or fields on one
of upstream's points. One module each, listed in `PATCHES.md`.

**Fix** — a change to upstream's own code, kept until upstream has it. Listed in `PATCHES.md`.

**Enrichment** — data an activity gets from outside Garmin after it is fetched: the **weather**
(Open-Meteo) and the **terrain** (the grade from the watch, the surfaces from Valhalla).

**Marker** — an `EnrichmentStatus` point: why an activity has no weather or no surface yet. A
`failed` marker is retried; the others are final.

**Catch-up** — the end of every cycle: the activities with a trace and a missing enrichment are
completed, newest first.

**Sentinel** — a value Garmin sends to mean "no measurement", such as a stress of −1 or −2. Never
stored as a value.

**Series** — what InfluxDB keys points by: a measurement and a full tag set. An activity written
under two `Device` tags is two series, a **duplicate**.

**Gap** — an activity that lacks something it should have: a trace without enrichment and without
marker, an outdoor activity with a distance but no trace.

**Orphan** — data no code of this fork writes any more: a sentinel stored before the fix, a field
or a tag left by an earlier writer.

**Fixture** — a recorded and anonymised response, replayed by the bench. **Recording** — the same,
before anonymisation; private, never in this repository.

**Archive** — the fork as it ran until the clean restart, tag `archive/extended-fetch-fields`.
