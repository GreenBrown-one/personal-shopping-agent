"""Market-implied value of specifications (hedonic regression over observed listings).

Instead of summing guessed component costs, the model asks what the market currently charges
for each specification: ordinary least squares of listing price on refresh rate and a Mini LED
indicator, fitted on the recall sample of comparable listings. A product's residual (price minus
the fitted value) says whether it is cheap or expensive for what it offers; residuals smaller
than about one residual standard deviation are within the model's noise.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

FEATURES = ("intercept", "refresh_hz", "mini_led")
MINIMUM_OBSERVATIONS = 8


@dataclass(frozen=True, slots=True)
class MarketObservation:
    """One comparable listing: price and the two priced features."""

    price: float
    refresh_hz: float
    mini_led: bool


@dataclass(frozen=True, slots=True)
class MarketModel:
    """Fitted coefficients with standard errors and residual spread."""

    coefficients: tuple[float, ...]
    standard_errors: tuple[float, ...]
    residual_sd: float
    observations: int
    mini_led_identified: bool

    def estimate(self, refresh_hz: float, mini_led: bool) -> float:
        row = (1.0, refresh_hz, 1.0 if mini_led else 0.0)
        return sum(beta * value for beta, value in zip(self.coefficients, row, strict=True))


def _invert(matrix: list[list[float]]) -> list[list[float]] | None:
    size = len(matrix)
    augmented = [
        [*row, *(1.0 if i == j else 0.0 for j in range(size))] for i, row in enumerate(matrix)
    ]
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) < 1e-9:
            return None
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        scale = augmented[column][column]
        augmented[column] = [value / scale for value in augmented[column]]
        for row in range(size):
            if row != column:
                factor = augmented[row][column]
                augmented[row] = [
                    a - factor * b for a, b in zip(augmented[row], augmented[column], strict=True)
                ]
    return [row[size:] for row in augmented]


def _least_squares(
    rows: list[tuple[float, ...]], prices: list[float]
) -> tuple[tuple[float, ...], tuple[float, ...], float] | None:
    size = len(rows[0])
    gram = [[sum(row[i] * row[j] for row in rows) for j in range(size)] for i in range(size)]
    inverse = _invert(gram)
    if inverse is None:
        return None
    moments = [
        sum(row[i] * price for row, price in zip(rows, prices, strict=True)) for i in range(size)
    ]
    coefficients = tuple(sum(inverse[i][j] * moments[j] for j in range(size)) for i in range(size))
    residuals = [
        price - sum(beta * value for beta, value in zip(coefficients, row, strict=True))
        for row, price in zip(rows, prices, strict=True)
    ]
    variance = sum(value * value for value in residuals) / (len(rows) - size)
    errors = tuple(math.sqrt(max(variance * inverse[i][i], 0.0)) for i in range(size))
    return coefficients, errors, math.sqrt(variance)


def fit_market_model(observations: Sequence[MarketObservation]) -> MarketModel | None:
    """Fit the model, or return None when the sample cannot identify the refresh price.

    Without any Mini LED listing in the sample, its coefficient is unidentified and fixed at 0.
    """

    if len(observations) < MINIMUM_OBSERVATIONS:
        return None
    prices = [item.price for item in observations]
    full = _least_squares(
        [(1.0, item.refresh_hz, 1.0 if item.mini_led else 0.0) for item in observations], prices
    )
    if full is not None:
        coefficients, errors, residual_sd = full
        return MarketModel(coefficients, errors, residual_sd, len(observations), True)
    reduced = _least_squares([(1.0, item.refresh_hz) for item in observations], prices)
    if reduced is None:
        return None
    coefficients, errors, residual_sd = reduced
    return MarketModel((*coefficients, 0.0), (*errors, 0.0), residual_sd, len(observations), False)
