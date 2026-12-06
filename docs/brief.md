# Project: Personal Garmin Training Coach

## Vision

Build a local-first Python application that analyses my personal Garmin training and health data, learns how I respond to training load, recovery, and nutrition, and produces explainable weekly training recommendations.

This is a long-term personal research project. Prioritize correctness, interpretability, maintainability, privacy, and incremental development over rapid feature development.

## Training context

The app is built around one person's training: endurance running combined with strength training, with activities recorded on a Garmin watch and nutrition logged in MacroFactor. The personal goals and details behind the original brief are kept out of this public copy, and all such preferences are configurable.

## Technical preferences

- Python for data processing and machine learning.
- Pandas for data analysis.
- Parquet for analytical datasets and SQLite for local persistence where appropriate.
- scikit-learn for initial machine-learning models.
- Matplotlib for exploratory visualizations.
- Streamlit for a local dashboard.
- Pytest for automated testing.
- Git for version control.
- A modular architecture with clear separation between data ingestion, feature engineering, analysis, models, recommendations, and presentation.
- Keep raw personal data, nutrition logs, health data, and credentials outside the code repository.

## Functional requirements

1. Import personal Garmin data using an officially supported access method where possible.
2. Support local activity-file imports as an alternative ingestion source.
3. Preserve raw data and make transformations reproducible.
4. Validate data quality, timestamps, units, missing values, and duplicate records.
5. Calculate daily and rolling training-load features across running, cycling, and strength training.
6. Analyse sleep, HRV, resting heart rate, stress, and other available recovery metrics.
7. Allow me to record subjective recovery, fatigue, soreness, illness, session RPE, and perceived performance.
8. Support MacroFactor exports as a separate, optional source for daily energy intake, protein, carbohydrate, fat, and body weight, depending on what the actual export contains.
9. Keep nutrition ingestion separate from MacroFactor Workouts/strength-session ingestion; do not assume they share an export format or availability.
10. Establish individual baselines and explain meaningful deviations.
11. Develop and evaluate interpretable personal prediction models.
12. Produce weekly training recommendations with explanations, uncertainty, and explicit constraints.
13. Provide visualizations of training history, recovery, nutrition trends, predictions, and recommendations.
14. Support retrospective evaluation of recommendations against subsequent outcomes.
15. Compare a baseline model that uses all non-nutrition features (Garmin, subjective journal, strength-session data, body weight) against an otherwise equivalent model that also uses nutrition features, to test whether nutrition data improves predictions or recommendations.

## Nutrition-data principles

- Inspect a real sample export and document its actual schema before implementing an importer. Do not invent columns, units, or export capabilities.
- Begin with a small, interpretable feature set: daily calorie intake, protein, carbohydrate, fat, and data-completeness indicators when available (body weight is imported alongside but treated as a non-nutrition feature; see below).
- Treat missing or incomplete food logs as missing/uncertain data, not as zero intake.
- Consider rolling averages and lagged intake features, but use only data that would have been available at the prediction time.
- Avoid adding many food-level or meal-timing features without a specific hypothesis and enough data to evaluate them.
- Nutrition logs and estimated exercise expenditure contain measurement error. Do not treat logged calories or derived energy availability as exact measurements or use them to diagnose a medical condition.
- Expenditure estimates and derived energy availability are out of scope for now; they may be added later.
- Body weight is a body measurement, not a nutrition feature: it belongs to the non-nutrition baseline. MacroFactor weight entries are the primary source; Garmin weight entries are secondary (used only for dates without a MacroFactor entry). Keep the source of each value. Compute smoothed weight trends from raw weigh-ins using trailing windows only.
- Exports reflect the data as it is now, not as it was on each historical date (logs can be edited retroactively). Keep each export snapshot so that "as-of" data can be reconstructed where it matters.
- Preserve nutrition data for exploratory analysis even if it does not improve the predictive model.
- Nutrition must remain an optional input: the application and the non-nutrition baseline must continue to work when nutrition data is absent.

## Machine-learning principles

- Begin with exploratory analysis and transparent rules, not complex models.
- Define each prediction target precisely before training a model.
- Establish naive and statistical baselines.
- Use chronological train/validation/test splits and avoid temporal leakage.
- Use only information that would have been available at the time of each historical prediction.
- Compare models against simple baselines and report appropriate metrics.
- For nutrition, use an ablation comparison: evaluate a baseline using all non-nutrition features against the same model plus a small, pre-defined set of nutrition features, scored on the same evaluation dates. Fix the target, features, metric, and what counts as a meaningful improvement before looking at results.
- Do not claim causal relationships from observational correlations.
- Do not assume Garmin recovery scores are ground truth.
- Document limitations caused by small datasets, missing data, logging quality, device changes, and measurement error.
- Keep recommendations conservative, explainable, and subject to hard safety constraints.

## Development workflow

Before writing code:

1. Propose a minimal architecture and repository structure.
2. Identify the main technical risks, particularly Garmin API access, historical data availability, and MacroFactor export format/coverage.
3. Recommend the smallest useful first milestone.
4. Identify decisions that require my input.
5. Produce an implementation plan with testable acceptance criteria.

Implement one milestone at a time. Explain unfamiliar technical concepts as we go. Add tests alongside functionality, run the relevant tests, and summarize changes after each milestone.

Do not invent API endpoints, fields, export formats, or access permissions. Do not expose credentials or commit personal health or nutrition data to Git. Do not send personal data to external services unless I explicitly approve it. Approved so far: OneDrive for data storage, and small samples (headers and a few rows) shared with Claude/Anthropic for schema inspection. Bulk personal data must not be shared with Anthropic; compute summaries locally instead.

Do not implement the entire project in one pass. Wait for my approval of the initial plan before creating the application.
