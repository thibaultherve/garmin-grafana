# garmin-grafana (fork) — agent instructions

This is the athlete's fork of [`arpanghosh8453/garmin-grafana`](https://github.com/arpanghosh8453/garmin-grafana).
It runs 24/7 on a Synology NAS and writes the `GarminStats` InfluxDB 1.11 database that Grafana,
the NAS's MCP servers and the Skopia app read. The branch the NAS runs is **`garvis`**: upstream's
`main` plus the additions listed in [`PATCHES.md`](PATCHES.md). The fork as it ran until the clean
restart is kept, never rewritten, under the tag `archive/extended-fetch-fields`.

Read first: [`PATCHES.md`](PATCHES.md) (what the fork adds, and how to resync with upstream),
[`CONTEXT.md`](CONTEXT.md) (the words), [`docs/adr/`](docs/adr/README.md) (the decisions).
Issues live in **Skopia's** tracker, labelled `fetcher` — see [`docs/agents/`](docs/agents/issue-tracker.md).

## The rules

1. **One module per addition.** An addition lives in `src/garmin_grafana/additions/`. Upstream's
   `garmin_fetch.py` only gets the lines that call it, each marked `# fork`. An upstream update
   can then conflict with those lines, never with an addition: the first patch of this fork was
   written against an older upstream file and silently erased five upstream commits.
2. **Same database, same names.** No measurement, field or tag is renamed: three readers depend
   on them. A new measurement is allowed; a renamed one is not.
3. **The four cleanliness rules**, each with its test in `tests/test_rules.py`:
   - *replayable*: points carry Garmin's own timestamps, never the clock, and an activity's
     series are deleted before they are rewritten;
   - *no sentinel*: Garmin's −1/−2 "no measurement" codes are never stored as values;
   - *all or nothing*: an enrichment writes all of its points or none;
   - *caught up*: an enrichment that could not complete leaves an `EnrichmentStatus` marker, and
     the next cycles complete it.
4. **Types never change.** ⚠️ InfluxDB 1.x drops a write whose field type differs from the one
   stored, and only logs it. Cast every number explicitly to the type production holds, and keep
   `src/garmin_grafana/tools/schema.json` in step (`python -m bench.schema`).

## The bench

Garmin, Open-Meteo and Valhalla are replaced by recorded responses (`tests/fixtures/recorded`),
and the fetcher writes into a real InfluxDB 1.11 started in Docker. A test checks the points in
the database, never how a module builds them.

    uv sync
    uv run pytest                    # needs Docker; about 4 minutes

- `python -m bench.run` runs one version of the fetcher, cycle by cycle, on the fixtures.
- `python -m bench.compare` lists, measurement by measurement, what two databases differ by.
  `tests/test_same_data.py` holds this branch to the archived one on the same inputs.
- `python -m bench.anonymise` turns a private recording into fixtures; `python -m bench.leaks`
  checks them. ⚠️ The shift that anonymises them is secret and stays with the private recording,
  outside this repository: whoever has it can undo the anonymisation.

A replay can reach nothing but `localhost`: any other connection fails.

## Deploy (on the NAS, each act with the athlete's explicit go)

1. `uv run pytest` passes, and `python -m garmin_grafana.tools.typeguard` against production
   reports 0 conflict.
2. Advance the `services/garmin-grafana` submodule of the NAS monorepo to the new commit.
3. `docker compose up -d --build garmin-fetch-data` — that service only.
4. Watch one cycle in the logs, then run `python -m garmin_grafana.tools.cleanliness` inside the
   container and compare it with the previous report.

The way back is the previous commit (or the archive tag) and the InfluxDB backup taken before.
