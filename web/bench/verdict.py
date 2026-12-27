"""Turns per-launch measurements into a win, a loss or a tie."""

from statistics import median

# How far the measured cost of the control's delay may sit from the delay itself.
CONTROL_TOLERANCE_MS = 0.5


def spread(values: list[float]) -> float:
    return max(values) - min(values)


def verdict(reference: list[float], candidate: list[float]) -> dict[str, object]:
    """Judge `candidate` against `reference` for a cost, where lower is better.

    Each list holds one value per browser launch. A difference no larger than
    the noisier side's own range between launches is not a result.
    """
    if len(reference) < 2 or len(candidate) < 2:
        raise ValueError("a verdict needs at least two launches of each side")
    difference = median(candidate) - median(reference)
    noise = max(spread(reference), spread(candidate))
    if abs(difference) <= noise:
        outcome = "tie"
    else:
        outcome = "win" if difference < 0 else "loss"
    return {"outcome": outcome, "difference": difference, "spread": noise}


def control_is_valid(reference: list[float], control: list[float], delay_ms: float) -> bool:
    """The harness can be trusted only if it sees a slowdown of known size."""
    result = verdict(reference, control)
    return (result["outcome"] == "loss"
            and abs(result["difference"] - delay_ms) <= CONTROL_TOLERANCE_MS)
