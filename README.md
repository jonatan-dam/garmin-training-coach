# Garmin training coach

A personal project. It collects my training and health data from Garmin, nutrition logs from MacroFactor and a short daily check-in, and uses them to suggest how to adjust each day's training. Everything runs locally on my PC, with a Streamlit dashboard, plus a small phone app on Cloudflare Workers for the check-in and the day's plan.

This is a public copy of a private repository. The development roadmap, Garmin's API specification and anything containing personal data are left out. The test data is made up, and so are the numbers in the mock-ups.

## How it works

### Data collection

The app fetches daily summaries, sleep, HRV and activities from the Garmin Personal API, and can backfill several years of history in resumable batches that respect the API's request limits. It also reads `.fit` activity files, MacroFactor exports, and the answers from the phone check-in.

### Processing

Raw responses are stored unchanged. A rebuild step turns them into tables (Parquet, plus SQLite for records that must not change), and validation checks flag implausible values such as heart rates above 230 or calorie entries far outside a normal range, without changing the data. The data dictionary in `docs/data_dictionary.md` describes every table.

### Features and models

From the tables the app builds daily features such as training load (TRIMP), recovery, sleep, nutrition and strength volume. `coach model compare` tests simple models, such as a ridge regression, week by week on weeks they were not trained on, and compares them with naive baselines like "your usual" and "yesterday".

### The daily card

A rule-based "referee" combines Garmin's own suggestions with things Garmin cannot see, such as the morning check-in, training in the other sport (running or lifting), Garmin's current training phase and elevation gain. Each line of the card says what to change and which fact it is based on. Every card is stored, and past cards can be replayed with different settings before a setting is changed.

### Strength planning

A strength planner works out the next session's exercises, weights and targets from the training log, and picks a lighter variant on hard days. The phone app can run a session set by set without the PC.

### Evaluation

Each analysis is written down in `docs/preregistration/` before it is run on real data, so the questions and the measure of success are fixed in advance. Finished evaluation periods are stored in an append-only SQLite database, so later data cannot change a result that has already been reported.

### Privacy

Personal data never enters the repository, and `.gitignore` blocks data files as a safety net. The Garmin API key is kept in Windows Credential Manager. The dashboard only listens on the local machine and sends no usage statistics, and logging is switched off on the Cloudflare Worker.

## Project layout

| Path | Contents |
|---|---|
| `src/coach/ingest` | Garmin API client, `.fit` decoding, MacroFactor import |
| `src/coach/transform`, `src/coach/validate` | Raw data to tables, and plausibility checks |
| `src/coach/features` | Feature tables |
| `src/coach/models`, `src/coach/evaluate` | Models, baselines and evaluation |
| `src/coach/recommend` | The referee and the daily card |
| `src/coach/strength` | Strength planner |
| `src/coach/app` | Streamlit dashboard |
| `journal_app/` | Phone app and Cloudflare Worker (JavaScript) |
| `tests/` | Python tests, all on synthetic data |

## Running it

You need [uv](https://docs.astral.sh/uv/) and a Garmin Personal API key. The app was developed on Windows.

```powershell
uv sync
uv run pytest
uv run coach init
uv run coach auth set-key
uv run coach fetch --from 2026-10-01 --to 2026-10-28
uv run coach dashboard
```

The full list of commands is in [docs/usage.md](docs/usage.md), and the phone app setup is in [docs/journal_app_setup.md](docs/journal_app_setup.md).

Built using Claude Code as a development tool.
