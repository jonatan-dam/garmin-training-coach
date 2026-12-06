# Usage

Full command reference for the coach. Goals and principles: `docs/brief.md`. The development roadmap is kept private because it contains personal health data.

## Setup

Requires [uv](https://docs.astral.sh/uv/). Personal data never lives in this repo; see `docs/data_dictionary.md` for the processed tables.

```powershell
uv sync
uv run pytest
uv run coach init              # config in %APPDATA%\coach, data in OneDrive\Documents\TrainingData
uv run coach auth set-key      # stores the Garmin Personal API key in Windows Credential Manager
uv run coach auth check
uv run coach fetch --from 2026-10-01 --to 2026-10-28
uv run coach summary
uv run coach probe             # how far back each data type goes
uv run coach backfill --from 2020-04-01   # whole history, month by month, newest first;
                                          # 500 requests per run (--max-requests), resumable
uv run coach exercises         # create or refresh exercise_regions.csv (lower, upper, calisthenics)
uv run coach dashboard         # open the local dashboard; Ctrl+C stops it (--port N to change port)
uv run coach nutrition review  # food and recovery seen together (--from / --to YYYY-MM-DD)
uv run coach model compare     # models against "your usual" and "yesterday" (--target rating|hrv)
```

`coach nutrition review` answers the questions fixed in `docs/preregistration/m10.md` before anyone looked: nights after unlogged days, nights after alcohol, and weeks below or above MacroFactor's estimate. It prints all 10 comparisons with their ranges, reads the processed tables and writes nothing. What it shows was seen together in your data; it does not show what food does. The dashboard's Nutrition page ends with the same tables, beside food and recovery week by week.

`coach model compare` is M11's comparison, fixed in `docs/preregistration/m11.md` before any model ran on real data. For two targets, the morning rating (predicted on the morning before the check-in) and the HRV score (predicted the evening before), it tests a straight-line model week by week on weeks it was not trained on: against "your usual" and "yesterday", and with M10's four food inputs against without them. Verdicts are read only on fixed 12-week stretches; between them the figures print as "so far", once a stretch has 40 rows (fewer show only their counts). It is terminal only: it reads the processed tables, and nothing reaches the referee's card, the phone or Today. From M11's note version 2 (with M12), each finished stretch is stored in the evaluation record (`evaluation.sqlite`) the first time it is shown and shows as stored from then on, so a later check-in or export cannot move a verdict; when today's data would give other figures, one more line shows them, marked "recomputed on today's data". Expect "too few" for the rating until about 28 check-ins have come in; the HRV history is a lead, not a test.

The dashboard listens on this PC only, sends no usage statistics, reads the processed tables and writes nothing. To update what it shows, use the commands it names (`coach fetch`, `coach journal sync`, `coach import-macrofactor`). Start it with `coach dashboard`: under a plain `streamlit run`, its pages refuse to show data.

After a Streamlit upgrade, run the network check, which renders every page on made-up data and lists anything a page tries to reach outside this PC (it needs Chrome):

```powershell
uv run python scripts/check_dashboard_network.py
```

## Phone view

The journal app's **Today** tab shows the numbers of the PC's Today page. The PC publishes them as one snapshot (`docs/data_dictionary.md`, "Phone snapshot"); the phone shows the latest with its age. Setup: `docs/journal_app_setup.md`, step 7.

```powershell
uv run coach update            # fetch the last 7 days (--days N), journal sync, rebuild, publish
uv run coach publish           # publish the tables as they are, without fetching
uv run coach schedule install  # run `coach update` 2 min after sign-in, then hourly while signed in
uv run coach schedule status   # the task's last and next runs, and the last update's steps
uv run coach schedule remove
```

`coach update` reports each step, and a failure in one does not stop the rest. With nothing new from Garmin or the journal, it skips the rebuild and still publishes, so the phone shows when the PC last checked. Its log, `%LOCALAPPDATA%\coach\update_log.jsonl`, holds steps, counts and times only. The task runs as you, only while you are logged on, and never wakes the PC; waking from sleep is M8c (roadmap D56). The interval is `[schedule] interval_minutes` in `config.toml` (default 60, from 15), the delay after sign-in `delay_minutes` (default 2).

## The referee (M9)

Garmin's daily suggestions keep planning the running and MacroFactor Workouts the lifting. The referee fits them together, acting only on facts neither can see: the morning check-in, the other sport, Garmin's phase and climbing. Each day's card says, line by line, what to change and which fact is behind it. You apply it by hand; nothing is written to Garmin or MacroFactor.

```powershell
uv run coach today             # today's card (--date YYYY-MM-DD for another day), recorded
uv run coach phase build       # record Garmin's phase when the watch shows a new one
uv run coach referee           # the last weeks (--history N): phase, cards, changes, climb, swaps
uv run coach referee replay --set steps_taper=1   # past cards with another setting, before changing it
uv run coach referee review    # a descriptive review: due after 4 and 12 weeks and at phase changes
uv run coach referee note "taper steps 2 to 1"   # why a setting changed, dated
uv run coach referee evaluate  # the cards against your next-day answers (M12), terminal only
```

`coach referee evaluate` is M12's evaluation, fixed in `docs/preregistration/m12.md` before anything related a card to what followed it. Each day's card of record is set beside the next morning's answers, as given that morning: how yesterday's training felt, and how it compared with the card (the check-in question added in questions version 3). Only training days done as the card said read its amounts. On each finished 12-week stretch two readings compare the share that felt too much and the share that felt too light with your limits (1 in 10 and 1 in 5), each with a 90 % range from resampling whole weeks, and need 30 such days; everything else is counts, including what the data can check (rest days kept, swaps, hills, the heads-up, sets to failure). Stretches start with the first full week whose next-day answers can all include the new question, and a finished stretch is stored in `evaluation.sqlite` the first time it is shown. A reading changes no setting: replay first, then `coach referee note`. It does not show what a card did, because the cards were not given at random. The replay now shows each differing day's next-day answers and counts the days by lighter and heavier, and the review counts the training days by what you did compared with the card.

Every number is a setting under `[referee]` in `config.toml` (`src/coach/recommend/settings.py` lists them with their defaults), and each card stores the settings it used. `coach update` makes today's and tomorrow's cards and sends them to the phone once `[referee] enabled = true`; deploy the Worker first (`docs/journal_app_setup.md`, step 8). The record is `referee.sqlite` in the database folder, backed up to OneDrive, and `coach rebuild` writes `referee.parquet` from it without making a card. The dashboard has the card on **Today** and a **Referee** page.

## The strength planner (M15)

For the lifting, the app plans and runs the sessions itself (roadmap M15, D98–D108): the next session of a rotation, each lift's weight, RM target and follow-ups from your log, with the referee's steps choosing a lighter rung on hard days. The method's values, decision tables and texts are not in this repository: they are read from a rules file and tables in your data folder (`TrainingData\strength\`), and the tests use a made-up rules file. The phone's **Strength** tab runs a session set by set with the PC off, or shows the card to run yourself; every set is queued like a journal entry and synced into `journal.sqlite`.

```powershell
uv run coach strength init        # empty table templates in TrainingData\strength\ (never overwrites)
uv run coach strength check       # every row checked; which parts can run (--show prints the tables)
uv run coach strength setup       # a proposed lifts.csv from your MacroFactor history, to confirm
uv run coach strength plan --dry-run   # the next occurrence of each session; stores nothing
uv run coach strength card        # the next session's card, and a page for printing (--session, --date)
uv run coach strength replay --set cap_beyond_goal=0   # stored plans with another setting
uv run coach strength review      # a descriptive review of a period
uv run coach strength note "why"  # a dated note: required after any change before new plans
```

`[strength] mode` in `config.toml` is `off` (the default), `practice` (plans on the phone for practice, nothing stored or sent back) or `live` (the switch). The app's caps, pace and rungs are settings under `[strength]` (`src/coach/strength/settings.py`); each stored plan keeps the settings and the rules file's version and SHA-256 it used, in `strength.sqlite` (append-only, backed up). `coach rebuild` writes `strength_log.parquet`, one row per set.
