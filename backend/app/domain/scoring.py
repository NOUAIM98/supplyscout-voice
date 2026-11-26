"""Deterministic lead scoring. No LLM involvement; unknown contributes 0 and says so."""
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Mapping

SCORING_VERSION = "v1"

# Tunable per client later; keep every weight in this one place.
WEIGHTS: Mapping[str, Mapping[str, int]] = {
    "timeline": {
        "0_3_months": 30, "3_6_months": 20, "6_12_months": 10,
        "12_plus_months": 0, "unknown": 0,
    },
    "financing": {"cash": 25, "pre_approved": 25, "needs_mortgage": 10, "unknown": 0},
    "budget": {"fits": 20, "no_overlap": 5, "unknown": 0},
    "area": {"stated": 10, "none": 0},
    "decision_maker": {"yes": 5, "other": 0},
    "viewing": {"yes": 10, "other": 0},
}
HOT_MIN = 70
WARM_MIN = 40


@dataclass(frozen=True)
class ScoredLead:
    score: int | None
    band: str
    reasons: list[str]
    version: str = SCORING_VERSION


def band_for_score(score: int) -> str:
    if score >= HOT_MIN:
        return "hot"
    if score >= WARM_MIN:
        return "warm"
    return "cold"


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _range(low: Any, high: Any) -> tuple[Decimal, Decimal] | None:
    if low is None and high is None:
        return None
    low = Decimal(str(low if low is not None else high))
    high = Decimal(str(high if high is not None else low))
    return (min(low, high), max(low, high))


def _budget(lead: Any, result: Any, weights: Mapping[str, int]) -> tuple[int, str]:
    if _get(result, "budget_confirmed", "unknown") != "yes":
        return weights["unknown"], "budget: unknown or not confirmed (0)"
    listing = _range(_get(lead, "listing_price_min"), _get(lead, "listing_price_max"))
    if listing is None:
        return weights["fits"], f"budget: confirmed, no listing range to compare (+{weights['fits']})"
    budget = _range(_get(result, "budget_min"), _get(result, "budget_max"))
    if budget is None:
        return weights["unknown"], "budget: confirmed but amount unknown (0)"
    lead_currency = (_get(lead, "currency") or "").upper()
    budget_currency = (_get(result, "budget_currency") or "").upper()
    if not lead_currency or not budget_currency or lead_currency != budget_currency:
        return weights["unknown"], "budget: currency not directly comparable to listing (0)"
    if budget[0] <= listing[1] and listing[0] <= budget[1]:
        return weights["fits"], f"budget: confirmed and overlaps listing range (+{weights['fits']})"
    return (
        weights["no_overlap"],
        f"budget: confirmed but outside listing range (+{weights['no_overlap']})",
    )


def score_lead(
    lead: Any, result: Any, weights: Mapping[str, Mapping[str, int]] = WEIGHTS
) -> ScoredLead:
    """Pure function: same lead/result always yields the same ScoredLead."""
    if _get(result, "opt_out_requested", False):
        return ScoredLead(None, "do_not_contact", ["opt-out requested during call"])
    if _get(result, "wrong_number", False):
        return ScoredLead(None, "invalid", ["wrong number reported during call"])
    if _get(result, "reached", "unknown") != "yes":
        return ScoredLead(None, "unreached", ["lead was not reached"])

    reasons: list[str] = []
    score = 0

    timeline = _get(result, "timeline", "unknown")
    points = weights["timeline"].get(timeline, 0)
    score += points
    reasons.append(
        "timeline: unknown (0)" if timeline == "unknown" else f"timeline: {timeline} (+{points})"
    )

    financing = _get(result, "financing", "unknown")
    points = weights["financing"].get(financing, 0)
    score += points
    reasons.append(
        "financing: unknown (0)" if financing == "unknown"
        else f"financing: {financing} (+{points})"
    )

    points, reason = _budget(lead, result, weights["budget"])
    score += points
    reasons.append(reason)

    areas = [area for area in (_get(result, "areas") or []) if str(area).strip()]
    if areas:
        points = weights["area"]["stated"]
        score += points
        reasons.append(f"area: {len(areas)} stated (+{points})")
    else:
        reasons.append("area: unknown, none stated (0)")

    decision = _get(result, "is_decision_maker", "unknown")
    if decision == "yes":
        points = weights["decision_maker"]["yes"]
        score += points
        reasons.append(f"decision maker: yes (+{points})")
    else:
        reasons.append(f"decision maker: {decision} (0)")

    viewing = _get(result, "viewing_requested", "unknown")
    if viewing == "yes":
        points = weights["viewing"]["yes"]
        score += points
        reasons.append(f"viewing requested: yes (+{points})")
    else:
        reasons.append(f"viewing requested: {viewing} (0)")

    return ScoredLead(score, band_for_score(score), reasons)
