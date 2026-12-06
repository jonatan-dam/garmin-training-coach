"""Fitting a model, version 1 (D75; docs/preregistration/m11.md, section 5).

One scikit-learn pipeline, fitted on the training rows only; test rows pass through the fitted
steps:

1. Fill: a missing input gets its median over the training rows, so it counts as typical. An
   input with no value in the training rows is 0 everywhere, so it carries nothing.
2. Scale: each input minus its training mean, divided by its training standard deviation
   (population). An input with no spread is centred, not divided, and gets no weight.
3. Ridge regression with an intercept and a fixed pull towards 0, alpha = 10, never tuned.

Ridge regression is a straight-line model: the prediction is the intercept plus the sum of
input x weight. The pull keeps a weight small unless the data clearly support it, and inputs that
move together share their weight. The weights are in target units per one training standard
deviation of each input, so they can be printed and read.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

ALPHA = 10.0  # section 5: fixed, never tuned


def make_pipeline() -> Pipeline:
    """The note's three steps, in order."""
    return Pipeline(
        [
            ("fill", SimpleImputer(strategy="median", keep_empty_features=True)),
            ("scale", StandardScaler()),
            ("ridge", Ridge(alpha=ALPHA, solver="cholesky")),
        ]
    )


def _matrix(rows: pd.DataFrame, inputs: tuple[str, ...]) -> np.ndarray:
    return rows[list(inputs)].to_numpy(dtype="float64", na_value=np.nan)


@dataclass(frozen=True)
class FittedModel:
    inputs: tuple[str, ...]
    pipeline: Pipeline
    clip: tuple[float, float] | None
    training_dates: pd.DatetimeIndex  # kept so the tests can check what each fit saw

    def predict(self, rows: pd.DataFrame) -> np.ndarray:
        if rows.empty:
            return np.array([], dtype="float64")
        predicted = self.pipeline.predict(_matrix(rows, self.inputs))
        if self.clip is not None:
            predicted = np.clip(predicted, *self.clip)
        return predicted.astype("float64")

    def weights(self) -> dict[str, float]:
        """Each input's ridge coefficient: target units per one training standard deviation."""
        coefficients = self.pipeline.named_steps["ridge"].coef_
        return {name: float(c) for name, c in zip(self.inputs, coefficients, strict=True)}


def fit(
    rows: pd.DataFrame, inputs: tuple[str, ...], clip: tuple[float, float] | None = None
) -> FittedModel:
    """The pipeline fitted on `rows` (columns `date`, `target` and `inputs`)."""
    pipeline = make_pipeline()
    pipeline.fit(_matrix(rows, inputs), rows["target"].to_numpy(dtype="float64"))
    return FittedModel(tuple(inputs), pipeline, clip, pd.DatetimeIndex(rows["date"]))
