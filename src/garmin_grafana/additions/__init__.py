"""What this fork adds to upstream's fetcher, one module per addition (see `PATCHES.md`).

Upstream's `garmin_fetch.py` only calls these modules: an upstream update can then conflict with
those few lines, never with the additions themselves. Every module follows the four rules of
`CLAUDE.md`: points carry Garmin's own timestamps, no Garmin sentinel is written as a value, an
enrichment writes all of its points or none, and what failed is marked and caught up later.
"""
