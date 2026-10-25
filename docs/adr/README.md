# Decisions

One file per decision. `ADR-NNN` and the `Dn` handles inside never move; a later ADR amends an
earlier one, and the last statement of a rule wins. Why the fork exists and stays a fork is
decided in Skopia's tracker (`thibaultherve/skopia`, ADR-034, spec #42); these ADRs hold what is
decided inside the fork.

- [ADR-001](0001-additions-run-from-what-influxdb-holds.md) — the additions are modules, and the enrichments run from what InfluxDB holds
- [ADR-002](0002-the-bench-replays-anonymised-recordings.md) — the bench replays anonymised recordings into a real InfluxDB
