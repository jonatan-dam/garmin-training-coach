# M8 mock-ups

Reference for building M8 and M8b. **Every number here is made up**; nothing reads personal data. Decisions and rules live in `docs/roadmap.md` (M8, M8b); where these differ, the roadmap wins.

| File | What it is |
|---|---|
| `today.png`, `training.png`, `recovery.png`, `nutrition.png` | The PC pages, as rendered from `mock_app.py.txt`. `training.png` predates two later decisions: time ran gets its own chart, and sets per muscle is added |
| `phone_today.png` | The phone's Today tab in the journal app's own style: before the check-in, after it, in the evening, and with old data. M8b, and its route is still open |
| `mock_app.py.txt` | Throwaway Streamlit app behind the PC pages. Not project code. Useful for its Altair recipes: time axis with week start and end, explicit baseline, pale column for a week without data, thin line plus 7-day median, the top strip for logged injury or illness |
| `network_check_spike.py.txt` | Throwaway script that renders an app in headless Chrome with every outside host blocked and lists the requests the page attempts. Starting point for `scripts/check_dashboard_network.py` |

The scripts have a `.txt` suffix so that `ruff` and `pytest` ignore them. Their paths came from a temporary folder and need adjusting before use.
