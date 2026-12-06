# Personal Garmin Training Coach

Local-first Python app that analyses personal Garmin training/health data and produces explainable weekly training recommendations.

- **Brief (source of truth for goals and principles):** `docs/brief.md`
- **Roadmap, decisions, and where we left off:** `docs/roadmap.md` — read its "Next session" section first.

## Working rules

- One milestone at a time. Wait for explicit approval before starting each milestone.
- Add tests alongside functionality, run them, and summarize changes at the end of each milestone.
- Explain unfamiliar technical concepts as they come up.
- Do not invent Garmin API endpoints, fields, or permissions — build only against the published Personal API Swagger spec.
- Do not invent MacroFactor export columns, units, or formats — build only from an inspected real sample. Nutrition and Workouts exports are separate sources.
- Never commit personal health data, nutrition logs, data files, or credentials. Data lives outside the repo (see D1 in the roadmap); tests use synthetic or non-personal fixtures only.
- External sharing is limited to roadmap D11: OneDrive for storage, and small samples (headers + a few rows) for Claude to inspect. Never read bulk personal data into the conversation; summarize it with a local script.
- Nutrition is optional: everything must work without MacroFactor data. Missing logs are missing, not zero.
- Garmin recovery scores (Body Battery, readiness, HRV status) are inputs, not ground truth. No causal claims from observational correlations.
- At the end of each session, update "Next session" in `docs/roadmap.md`.

## Tooling

- Python managed by `uv` (Python itself is not on PATH; use `uv run`).
- Stack: Pandas, Parquet, SQLite, scikit-learn, Matplotlib, Streamlit, pytest.
- Shell is Windows PowerShell 5.1.
