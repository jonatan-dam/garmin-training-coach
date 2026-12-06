# Garmin training coach

A personal project, built with Claude Code. It reads my training and health data from Garmin, nutrition logs from MacroFactor and a short daily check-in, and turns them into daily training suggestions. It runs locally on my PC with a Streamlit dashboard. A small phone app on Cloudflare Workers handles the check-in and shows the day's plan.

This is a public copy of a private repository. The development roadmap, Garmin's API specification and anything containing personal data are left out. The test data is made up, and so are the numbers in the mock-ups.

## How it works

The data is fetched and stored unchanged, then turned into tables (Parquet and SQLite), with checks that flag implausible values. From those tables the app builds features such as training load, recovery and nutrition. A set of rules then decides the day's suggestion, and each suggestion lists the facts it is based on.

Analyses and model comparisons are written down in `docs/preregistration/` before they are run on real data, and models are tested on weeks they were not trained on.

Personal data is never stored in the repository, and the Garmin API key is kept in Windows Credential Manager.

## Running it

Needs [uv](https://docs.astral.sh/uv/) and a Garmin Personal API key. It was developed on Windows.

```powershell
uv sync
uv run pytest
uv run coach init
uv run coach auth set-key
uv run coach fetch --from 2026-10-01 --to 2026-10-28
uv run coach dashboard
```

The full list of commands is in [docs/usage.md](docs/usage.md).
