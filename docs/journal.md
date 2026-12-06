# Journal specification

Subjective data the app cannot measure. Used by the stopgap form (Microsoft Forms) now and by the phone app (D5) later; both must use exactly these questions, scales, and anchors. **Never change an anchor once logging has started** — that breaks the time series. Add new questions instead, and record the date they were introduced.

Do not ask for anything Garmin or MacroFactor already records (HRV, resting HR, sleep duration, Body Battery, food, alcohol, weight).

## Morning check-in (daily, ~30 s)

Log after waking, **before looking at Garmin scores**, so your rating is not anchored to the watch. Scores seen on the dashboard count as Garmin's for `saw_garmin_first`; the question itself does not change.

| Field | Type | Scale / options |
|---|---|---|
| `recovery` | required | Perceived recovery 0–10. 0 = very poorly recovered / extremely tired; 5 = adequately recovered; 10 = very well recovered / highly energetic. **Primary model target.** |
| `sleep_quality` | required | 1–5. 1 = very poor, 3 = normal, 5 = very good |
| `fatigue` | required | 1–5. 1 = fresh, 3 = normal, 5 = exhausted |
| `soreness` | required | 1–5. 1 = none, 3 = noticeable, 5 = very sore |
| `stress` | required | Life stress, 1–5. 1 = very relaxed, 3 = normal, 5 = very stressed |
| `yesterday_training` | required | Yesterday's training, all together, felt: Too light / About right / Too much / No training |
| `yesterday_vs_card` | required | Yesterday's training, compared with the card: As it said / More than it said / Less than it said / Didn't see the card |
| `illness` | required | None / Mild, above the neck only (runny nose, sore throat) / Below the neck or fever (chest, aches, stomach, fever) |
| `injury_running` | required | Effect of any pain/injury on running: None / Niggle, can run normally / Limits running / Prevents running |
| `injury_strength` | required | Effect of any pain/injury on strength training: None / Niggle, can train normally / Limits strength training / Prevents strength training |
| `pain_location` | optional | Free text, e.g. "left Achilles" |
| `saw_garmin_first` | required | Yes / No — did you see Garmin's scores before answering? |
| `notes` | optional | Free text: travel, late night, unusual events |

`illness` and the two injury fields feed hard safety constraints in recommendations (illness lockouts, injury caution). The injury fields are kept per modality so that a drop in running or strength volume during "Limits"/"Prevents" periods is attributed to injury, not to fitness changes or choice: such periods are flagged in load features, baselines, and model evaluation.

**The check-in drives the referee's daily card (M9, D58–D59).** Every answer counts as given, against these anchors, never against a trailing "usual". The cut-offs are D43's: recovery 3 or lower; sleep quality 1–2; fatigue, soreness or life stress 4–5.
- **Running:** illness below the neck or fever means no training that day and easy runs for the rest of that Monday-to-Sunday week. Illness above the neck means easy only, if you train. An injury that prevents running means no running; one that limits it means easy runs only. Two or more of the five scales past their cut-offs also mean easy runs only.
- **Strength:** each scale past its cut-off, and illness above the neck, makes the day's strength one step lighter (one set fewer per exercise). An injury that limits strength training adds 2 steps. Illness below the neck or an injury that prevents strength training means no strength that day.

`yesterday_training` was added in questions version 2 (M9, 2026-11-06, D64). It is the most direct sign of whether the referee's balance is right, and it is reported in `coach referee review`; no rule reads it. Entries of version 1 stay valid without it, including one queued on the phone before the deploy.

`yesterday_vs_card` was added in questions version 3 (M12, 2026-11-07, D81). "The card" is yesterday's referee card, as you saw it on the phone or the PC. If you did more of one thing and less of another, pick the bigger difference. No rule reads it and the card does not change. M12's evaluation reads it to tell which training days were done as the card said (`docs/preregistration/m12.md`). Entries of versions 1 and 2 stay valid without it.

## Post-session entry (per session, ~20 s)

Log about 30 minutes after finishing.

| Field | Type | Scale / options |
|---|---|---|
| `sport` | required | Run / Trail run / Ride / Strength / Hike / Other |
| `session_rpe` | required | Effort for the whole session, 0–10. 0 = rest, 2 = easy, 3 = moderate, 5 = hard, 7 = very hard, 10 = maximal |
| `performance` | required | Compared with what you expected, 1–5. 1 = much worse, 3 = as expected, 5 = much better |
| `notes` | optional | Free text |

Matching to Garmin activities: by date + sport; if two sessions of the same sport fall on one day, add the approximate start time to `notes`. Session load is computed later as `session_rpe × duration` (duration from Garmin).

## Strength session (M15)

Not a form of questions: the phone's **Strength** tab records a whole lifting session as one entry of kind `strength`, from the plan the PC published (roadmap M15, D103). Before the first lift it asks one question: a long or hard run yesterday, or one on Garmin's plan for tomorrow (yes puts the lower-body lifts at the floor). Then, live, one tap per set: after the RM its reps and letter (with optional taps for broken form, 4 or more left, draining), after each follow-up its letter (with taps for technique slipping, too hard, and pain, which ends that lift). Rest is timed between taps, never typed. With **Use the card** you run the session from the card and log it afterwards in a form where every planned set is filled in. A session in progress is kept on the phone, so a reload or a lost signal loses nothing, and the phone keeps the last list of recent entries it loaded, so without signal the session's dose still uses the day's check-in; the entry is queued and sent like every entry. What the entry holds is in `src/coach/strength/log.py` and `docs/data_dictionary.md`.

## Dates

The entry date is the submission timestamp's local date. To log a missed entry later: in the phone app, pick the date with the date picker (defaults to today, up to 60 days back; added 2026-10-28); in the stopgap forms, put `for YYYY-MM-DD` at the start of `notes`.
