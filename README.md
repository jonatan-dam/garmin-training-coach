# Garmin Training Coach

A local-first Python application that analyses my own Garmin training and health data, together with nutrition logs and a short daily check-in, and turns them into **explainable daily training recommendations**. It is a long-running personal project, built to be careful with both the statistics and the privacy of the data.

> This is a public snapshot of a private repository. The development roadmap, Garmin's API specification and anything containing personal data were left out. All test data is synthetic, and the mock-ups use made-up numbers.

## What it does

- **Ingests data from several sources:** the Garmin Personal API (daily summaries, sleep, HRV, activities), raw `.fit` activity files, MacroFactor nutrition and workout exports, and a daily subjective check-in from a phone app.
- **Builds a clean feature pipeline:** raw responses are stored unchanged. They are then transformed into validated Parquet tables (training load/TRIMP, recovery, sleep, nutrition, strength volume), with plausibility checks that flag bad rows and never silently change them.
- **Makes explainable recommendations:** a rule-based "referee" combines Garmin's own suggestions with facts Garmin can't see, such as the morning check-in, the other sport and climbing. Every line of the daily card says what to change and which fact is behind it.
- **Evaluates honestly:** each analysis and model comparison is **pre-registered** (`docs/preregistration/`) before it is run on real data. Models are tested walk-forward on weeks they weren't trained on, against simple baselines ("your usual", "yesterday"). Finished evaluation periods are stored append-only, so later data can't quietly move a verdict.
- **Plans strength sessions:** a strength planner sets each lift's weight and target from the training log, and adjusts on hard days.
- **Has two user interfaces:**
  - a local **Streamlit dashboard** (Today, Training, Recovery, Nutrition and Referee pages) that runs on this PC only and is tested to make no outside network calls
  - a **phone PWA** on Cloudflare Workers + D1 for the daily check-in, today's card and running strength sessions offline, kept in sync with the PC

## Architecture

```
Garmin API / .fit files / MacroFactor / phone journal
        │  ingest (raw, unchanged)
        ▼
   raw store ──► transform + validate ──► Parquet tables (+ SQLite for append-only records)
                                              │
                    ┌─────────────────────────┼──────────────────────────┐
                    ▼                         ▼                          ▼
             features & models         referee (rules)           strength planner
           (walk-forward evaluation)          │                          │
                    └──────────────► Streamlit dashboard ◄──────────────┘
                                              │ publish snapshot
                                              ▼
                                   phone PWA (Cloudflare Worker + D1)
```

| Package | Responsibility |
|---|---|
| `src/coach/ingest` | Garmin Personal API client (auth, rate-limited backfill), `.fit` decoding, MacroFactor import |
| `src/coach/transform`, `validate` | Raw → tidy tables, coverage reports, plausibility checks |
| `src/coach/features` | Daily, session, recovery, nutrition, strength and TRIMP features |
| `src/coach/models`, `evaluate` | Ridge models, baselines, walk-forward comparison, frozen evaluation records |
| `src/coach/recommend` | The referee: rules, settings, cards, replay and reports |
| `src/coach/strength` | Strength planner and session engine |
| `src/coach/app` | Streamlit dashboard |
| `journal_app/` | Phone PWA and Cloudflare Worker (JavaScript, Vitest tests) |

## Privacy by design

- **No personal data in the repo.** Personal data never enters the repository. `.gitignore` blocks data file types, and the tests use synthetic fixtures only.
- **Credentials stay out of code.** The Garmin API key is stored in Windows Credential Manager. The Worker's allowed users are set as secrets, never committed.
- **No telemetry.** The dashboard binds to localhost and sends no usage statistics. Logging and observability are switched off on the Worker, and a test keeps them off.

## Tech

Python 3.12 · pandas · PyArrow/Parquet · SQLite · scikit-learn · Streamlit · Altair · httpx · pytest · uv · ruff — JavaScript · Cloudflare Workers + D1 · Vitest

## How I built this

I designed and directed this project, and I wrote most of the code together with **Claude Code** as an AI pair programmer, working one milestone at a time. Most commits in the private repository are co-authored with it. `CLAUDE.md` contains the working rules I set for that collaboration, for example:
- no invented API fields
- tests with every change
- no personal data in the conversation

My own work was the problem framing, the statistical design (pre-registration, walk-forward evaluation, baselines), the privacy decisions, reviewing and testing every change, and checking the results against my real data.

## Running it

Requires [uv](https://docs.astral.sh/uv/) and a Garmin Personal API key. Developed on Windows.

```powershell
uv sync
uv run pytest
uv run coach init
uv run coach auth set-key
uv run coach fetch --from 2026-10-01 --to 2026-10-28
uv run coach dashboard
```

The full command reference is in [`docs/usage.md`](docs/usage.md). The processed tables are described in [`docs/data_dictionary.md`](docs/data_dictionary.md), and setup for the phone app is in [`docs/journal_app_setup.md`](docs/journal_app_setup.md).
