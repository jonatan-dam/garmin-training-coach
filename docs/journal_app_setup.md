# Phone journal: one-time setup

The journal app is a Cloudflare Worker (`journal_app/`) with a D1 database, behind Cloudflare Access. Everything below fits Cloudflare's free plans. Run commands from `journal_app\` in PowerShell, using `npm.cmd` / `npx.cmd`: this PC's PowerShell policy (AllSigned) blocks the unsigned `npm.ps1` / `npx.ps1` wrappers. Steps marked **verify** depend on Cloudflare's current dashboard; note anything that differs here.

Until step 5 is done, the deployed Worker refuses every request (no Access settings → deny all), so a half-finished setup is never open.

## 1. Account and tools

1. Create a free Cloudflare account and verify the email.
2. `npm.cmd install` (needs Node 22 or newer).
3. `npm.cmd test`: the Worker's tests run locally and need no account.
4. `npx.cmd wrangler login`: opens the browser to authorise wrangler (Cloudflare's CLI) for your account.

## 2. Database

1. `npx.cmd wrangler d1 create coach-journal --location weur`: creates the database, with a hint to store it in western Europe.
2. Copy the printed `database_id` into `wrangler.toml`.
3. `npx.cmd wrangler d1 migrations apply coach-journal --remote`: creates the tables.

## 3. Deploy

1. `npx.cmd wrangler secret put ALLOWED_EMAILS`: enter your email address. This is a second allowlist inside the Worker. Secrets are stored encrypted by Cloudflare and are never in the repo.
2. `npx.cmd wrangler deploy`: prints the URL, `https://coach-journal.<subdomain>.workers.dev`. Opening it now gives `{"error":"forbidden"}`, as intended.

## 4. Access (login)

1. Dashboard → **Zero Trust**: pick a team name (it becomes `https://<team>.cloudflareaccess.com`; choose something neutral, it is visible in the login page URL) and the **Free** plan. **Verify:** it may ask for a payment card even on the free plan.
2. Zero Trust → **Integrations** → **Identity providers**: if **One-time PIN** is not listed under *Your identity providers*, select **Add new identity provider** → **One-time PIN**.
3. Service token for the PC (created first, so the application below can reference it): Zero Trust → **Access controls** → **Service credentials** → **Service Tokens** → **Create Service Token**. Name `coach-pc`; duration: the longest offered (or non-expiring). Copy the **Client ID** and **Client Secret** somewhere safe for step 6; the secret is shown only once.
4. Access application: Zero Trust → **Access controls** → **Applications** → add an application → **Self-hosted**.
   - Domain: `coach-journal.<subdomain>.workers.dev` (the URL from `wrangler deploy`).
   - Session duration: 7 days (D55: it was 1 month before the phone view; a lost or unlocked phone stays logged in that long). Sessions can be revoked at once under Zero Trust → **My Team** → **Users** (**verify**).
   - Login methods: One-time PIN.
   - Policy 1 `me`: action **Allow**, include **Emails** = your email address.
   - Policy 2 `pc`: action **Service Auth**, include **Service Token** = `coach-pc`. (Service Auth means: accept the token in place of a login.)
   - **Verify:** the wizard's exact field names; anything else can stay at its default.
5. Copy the **Application Audience (AUD) Tag**: Access controls → Applications → **Configure** on the application → **Additional settings**.
6. `npx.cmd wrangler secret put SERVICE_TOKEN_USERS`: enter `{"<Client ID>": "<your email>"}` on one line, e.g. `{"abc123.access": "me@example.com"}`. This maps the PC's token to your entries.

Not recommended here: the Worker's own **Access** tab ("Protect this Worker behind Access"). Its built-in policy choices are "Cloudflare account" or "Email domain"; the latter (e.g. gmail.com) would let every Gmail user past Access. The self-hosted application above lets you allow exactly one email.

## 5. Connect the Worker to Access

1. In `wrangler.toml`, set `ACCESS_TEAM_DOMAIN = "https://<team>.cloudflareaccess.com"` and `ACCESS_AUD = "<AUD tag>"`. Neither is secret. The team name is the one chosen in step 4.1; it is also shown under Zero Trust → **Settings** → **Team name and domain** (**verify**).
2. `npx.cmd wrangler deploy`.
3. On the phone: open the Worker URL (`https://coach-journal.<subdomain>.workers.dev`, not the team domain, whose home page is an unused "App Launcher"), log in with the emailed PIN, and add the page to the home screen.

## 6. Connect the PC

1. Add `journal_url = 'https://coach-journal.<subdomain>.workers.dev'` to `%APPDATA%\coach\config.toml`.
2. `uv run coach journal set-token`: paste the Client ID and the Client Secret (hidden). They go to Windows Credential Manager.
3. Make one test entry on the phone, then `uv run coach journal sync`.

## 7. Phone view (M8b): the Today tab

The PC publishes one snapshot of its Today page to the Worker, and the Today tab shows it. Each step below changes something outside the PC, so run them yourself, in this order.

1. **Check the branch first:** `npm.cmd test` (Worker and Today tab) and `uv run pytest` from the repository root. A security review of the branch runs before the first deploy (roadmap M8b, acceptance 8).
2. **Database:** `npx.cmd wrangler d1 migrations apply coach-journal --remote`. It adds the `snapshots` table (`migrations/0002_snapshot.sql`) and leaves the entries as they are. **Verify:** it lists only `0002_snapshot.sql` as new. On the first deploy (2026-11-06) it failed once with Cloudflare error 7403 although the login had D1 write access; running it again worked. `npx.cmd wrangler d1 migrations list coach-journal --remote` shows what is still pending.
3. **Deploy:** `npx.cmd wrangler deploy`. `wrangler.toml` switches Worker logs, traces, issue reports and Logpush off explicitly. **Verify** in the dashboard: Workers → `coach-journal` → **Observability** shows logs off.
4. **Access settings (D55):**
   - The application's session duration: 7 days (step 4.4).
   - A second login factor, if the Free plan offers it: Zero Trust → **Settings** → **Authentication** (**verify** the place; authenticator app, security key or the phone's biometrics). Write down whether it exists: encrypting the snapshot on the PC is revisited only if it does not.
5. **First publish, by hand:** `uv run coach publish` on the PC, then open the journal app on the phone → **Today**. The page shows what the PC published, with its time.
6. **Automatic runs:** `uv run coach schedule install`. From then on `coach update` runs about 2 minutes after you sign in, and on every full hour while you are signed in. It runs only while you are logged on and never wakes the PC. `uv run coach schedule status` shows the last and next runs and the last run's steps; `uv run coach schedule remove` takes the task away again. Right after installing, status shows the next full hour as the next run. To test a run at once: `schtasks /Run /TN coach-update`, wait a minute, then `uv run coach schedule status`. (Until 2026-11-07 the hourly runs repeated from the sign-in trigger, which never fired on this PC. Run `coach schedule install` again after updating from an older version.)
7. **The week's check (acceptance 7):** in normal use, the phone should show new data within a few minutes of each PC start. Compare one day with `uv run coach recovery`. On a morning after the PC was off, the page should say when it was last updated and that last night is not in yet.

What the service token can do now: read your entries and replace your snapshot, nothing else. Rotating it (below) works as before.

Removing the phone view: `uv run coach schedule remove` on the PC, then `npx.cmd wrangler d1 execute coach-journal --remote --command "DELETE FROM snapshots"` to delete the snapshot itself. D1's Time Travel can still restore it for 7 days, and it cannot be switched off (D55).

## 8. The referee's card (M9)

The Today tab shows the referee's card for the day once you have checked in, resolved with your own answers on the phone (roadmap D63). The PC sends a card for today and one for tomorrow with each snapshot. Run these yourself, in this order: the PC must not send cards before the Worker accepts them.

1. **Check the branch first:** `npm.cmd test` and `uv run pytest`.
2. **Deploy:** `npx.cmd wrangler deploy`. No migration is needed. The Worker then accepts the snapshot's `cards` and the check-in's new question ("Yesterday's training, all together, felt", questions version 2). Entries of version 1 stay valid, including one queued on the phone before the deploy. **Verify:** reload the journal app on the phone. The morning form shows the new question after "Life stress".
3. **Create the two generic workouts in Garmin Connect** (scope item 5): "Easy (HR cap)" and "Hills (HR cap)". Each is one open step, ended with the lap button, with your watch's heart-rate zone 2 as the target. Garmin's app syncs them to the watch. Other names work too: set `easy_workout` and `hills_workout` under `[referee]` in `config.toml`.
4. **Turn the cards on:** add to `%APPDATA%\coach\config.toml`:

   ```toml
   [referee]
   enabled = true
   race_date = 2027-06-05   # placeholder: check it against your Garmin Connect calendar
   ```

   Until then, `coach update` neither makes cards nor sends them, so a Worker deployed before M9 keeps accepting the snapshot. Making a card stores it in `referee.sqlite` (the record, D62).
5. **First card, by hand:** `uv run coach today` prints today's card and records it. `uv run coach publish` then sends today's and tomorrow's cards. On the phone: check in, open **Today**, and the card appears at the top.
6. **When the watch shows a new Garmin phase** (base, build, peak, taper; about 3 times before the race): `uv run coach phase build` (or the phase shown). The taper starts 2 weeks before the race date by itself.

If the PC sends cards before the Worker is deployed, the Worker refuses the whole snapshot ("unknown key 'cards'"): `coach update` reports the publish as failed, and the phone keeps the previous snapshot until the deploy.

## 9. The question "compared with the card" (M12)

The morning check-in gains "Yesterday's training, compared with the card" (questions version 3, roadmap D81), right after "Yesterday's training, all together, felt". No rule reads it and the card does not change.

1. **`main` first:** the question's commit is on `main` in the repository folder, so the PC's hourly sync knows version 3 before the phone sends one. A PC still on version 2 would report those entries as invalid and leave the new answer out of `journal_morning`.
2. **Check:** `npm.cmd test` in `journal_app\` and `uv run pytest` from the repository root.
3. **Deploy:** `npx.cmd wrangler deploy` from `journal_app\`. No migration is needed. Entries of versions 1 and 2 stay valid, including one queued on the phone before the deploy.
4. **Verify:** reload the journal app on the phone (an open page keeps the questions it loaded). The morning form shows the new question after "Yesterday's training, all together, felt". After the next check-in and `coach journal sync` (or the hourly run), the entry has `questions_version` 3.

## 10. The strength planner (M15)

The app adds an entry kind, `strength` (one lifting session, D103), a **Strength** tab, an offline copy of the page (`sw.js`), and a `strength` block in the snapshot (D102). The order matters: the PC must know the new kind before a phone sends one, and the Worker must accept the block before the PC sends it. Each step below is yours, run when you decide.

1. **`main` first:** the sync's knowledge of the `strength` kind is on `main` in the repository folder, so the hourly sync checks those entries instead of reporting them as invalid.
2. **Check:** `npm.cmd test` in `journal_app\` and `uv run pytest` from the repository root.
3. **Database:** `npx.cmd wrangler d1 migrations apply coach-journal --remote`. It copies the entries into a table whose kind check also allows `strength` (`migrations/0003_strength.sql`); every entry, its change number and its deletion mark stay as they are. **Verify:** it lists only `0003_strength.sql` as new; `npx.cmd wrangler d1 migrations list coach-journal --remote` shows nothing pending.
4. **Deploy:** `npx.cmd wrangler deploy` from `journal_app\`. The Worker then accepts strength entries and the snapshot's `strength` block. **Verify:** reload the journal app on the phone; a **Strength** tab appears. Until `[strength] mode` is set it says that the PC sends no plans.
5. **Practice, if you like:** `[strength] mode = "practice"` in `%APPDATA%\coach\config.toml`, then `uv run coach publish`. The tab steps through the next session; nothing you enter is kept or sent. The plans need a valid rules file, tables and lifts (`uv run coach strength check`).
6. **Offline:** after one visit with signal, the page opens without it (the browser keeps a copy of the page's own files, never your data). The page itself keeps, in the phone's storage, the last snapshot and the last list of recent entries it loaded, your check-ins among them, so a session's dose still uses the day's check-in without signal. Check it once in airplane mode. If it proves unreliable behind Cloudflare Access, use **Use the card**, which needs nothing beyond the page already open.

If the PC sends the `strength` block before the deploy, the Worker refuses the whole snapshot ("unknown key 'strength'"): `coach update` reports the publish as failed and the phone keeps the previous snapshot.

**The switch (stage 3, D106).** Again each step is yours, in this order:

7. **`main` first:** stage 3 is on `main` in the repository folder. M12's note version 3 goes there on its own before it (D106).
8. **Check:** `npm.cmd test` in `journal_app\` and `uv run pytest` from the repository root.
9. **Deploy before the switch:** `npx.cmd wrangler deploy` from `journal_app\`. No migration is needed. The phone's copy of the card logic (`public/referee.js`) then knows rules version 3, where the card's strength line is the planner's session and its rung. A page loaded before the deploy would show a version-3 card's strength line in M9's words. **Verify:** reload the journal app on the phone (an open page keeps what it loaded).
10. **The switch:** `[strength] mode = "live"` in `%APPDATA%\coach\config.toml`. The next `coach update` (or `uv run coach publish`) records the day in `strength.sqlite`, once, and stores the plans. Cards from that date on are rules version 3; earlier ones stay as they were. Then `uv run coach referee note "the strength planner replaces MacroFactor's program"`.
11. **The log as the source:** `uv run coach rebuild`. From the switch date the app's log gives the training load's strength volume and the dashboard's tonnage by region, on the dates it has, and a watch strength activity is matched to the logged session by time. MacroFactor's export stays the history before the switch.

**Office micro-sessions (D109).** A micro-session is a `strength` entry of type `micro`, so the database needs no migration. Again each step is yours, in this order:

12. **`main` first:** D109 is on `main` in the repository folder, so the hourly sync checks micro entries instead of reporting them as invalid. From then on the planner prepares micro-sessions, Monday to Friday by default (`[strength] micro_days`), as soon as `TrainingData\strength\micro.csv` lists an item or a lift is marked `move`. The snapshot's micro block passes the Worker before the deploy too: the Worker checks only the snapshot's top-level keys and its limits, and the phone ignores what it does not know yet.
13. **Check:** `npm.cmd test` in `journal_app\` and `uv run pytest` from the repository root.
14. **Deploy:** `npx.cmd wrangler deploy` from `journal_app\`. The Worker then accepts micro entries, and on micro weekdays the Strength tab shows the **Micro-session (10 min)** card: the items, the countdown, the leg question when an item is lower-body, **Done as planned** and **Edit**. **Verify:** reload the journal app on the phone (an open page keeps what it loaded).
15. **Move the lifts:** add a `micro` column to `TrainingData\strength\lifts.csv`, with `move` on each tier-3 lift to be done in micro-sessions, then `uv run coach strength check`. Not before step 12: the code before D109 reports the unknown column and turns the planner off. A moved lift with no `estimate_kg` that no main session has weighed shows "your choice" with a note: enter the weight under **Edit** the first time.
16. **A week in practice (M14):** with `[strength] mode = "practice"` the card shows one item a day, and nothing you enter is kept or sent. Try the countdown and the one tap in the office.
17. **From the switch:** with `[strength] mode = "live"` the first stored plan with micro-sessions on records the micro start in `strength.sqlite`, once. From that day the cards are rules version 4, and micro-sessions plan one item a day for 3 weeks (`micro_start_weeks`), then two. Then `uv run coach referee note "office micro-sessions (rules version 4)"`; if the switch and the micro start fall on the same day, one note can name both. If the switch came before step 12, run `uv run coach strength note "office micro-sessions (D109)"` after step 12 first: the new settings differ from the stored plan's, so no new plan is stored until a note follows (D105). The record counts micro-sessions from the switch date at the next `coach rebuild` (step 11).

## Later: Google login or more users

- **Google login:** create a Google OAuth client in Google Cloud Console with redirect URI `https://<team>.cloudflareaccess.com/cdn-cgi/access/callback`, add **Google** under Zero Trust → Settings → Authentication, and enable it on the journal application. No code or data change: the Worker sees the same verified email either way, so sign in with the same address.
- **Another user:** add their email to the Access policy and to `ALLOWED_EMAILS` (comma-separated). Each user sees only their own entries. Access's free plan covers up to 50 users.
- **Rotate the service token:** create a new token, update the policy and `SERVICE_TOKEN_USERS`, run `coach journal set-token`, then delete the old token.
