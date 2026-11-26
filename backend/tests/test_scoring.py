from decimal import Decimal

import pytest

from backend.app.domain.scoring import SCORING_VERSION, WEIGHTS, band_for_score, score_lead

LEAD = {"listing_price_min": Decimal("420000"), "listing_price_max": Decimal("480000"),
        "currency": "USD"}
NO_RANGE_LEAD = {"listing_price_min": None, "listing_price_max": None, "currency": None}
UNKNOWN = {
    "reached": "yes", "opt_out_requested": False, "wrong_number": False,
    "timeline": "unknown", "financing": "unknown", "budget_confirmed": "unknown",
    "budget_min": None, "budget_max": None, "budget_currency": None, "areas": [],
    "is_decision_maker": "unknown", "viewing_requested": "unknown",
}
HOT = {**UNKNOWN, "timeline": "0_3_months", "financing": "cash", "budget_confirmed": "yes",
       "budget_min": Decimal("400000"), "budget_max": Decimal("500000"),
       "budget_currency": "USD", "areas": ["Demo Harbour", "Demo Old Town"],
       "is_decision_maker": "yes", "viewing_requested": "yes"}


@pytest.mark.parametrize("score,band", [
    (0, "cold"), (39, "cold"), (40, "warm"), (69, "warm"), (70, "hot"), (100, "hot"),
])
def test_band_boundaries(score, band):
    assert band_for_score(score) == band


@pytest.mark.parametrize("result,expected_score,expected_band", [
    (HOT, 100, "hot"),
    # 30 + 25 + 20 + 10 (area), no decision maker, no viewing = 85 → hot
    ({**HOT, "is_decision_maker": "no", "viewing_requested": "no"}, 85, "hot"),
    # 20 + 10 + 20 + 10 = 60 → warm
    ({**UNKNOWN, "timeline": "3_6_months", "financing": "needs_mortgage",
      "budget_confirmed": "yes", "budget_min": Decimal("300000"),
      "budget_max": Decimal("450000"), "budget_currency": "USD", "areas": ["Demo Harbour"]},
     60, "warm"),
    # 30 + 10 = 40 → warm (lower boundary reachable with real weights)
    ({**UNKNOWN, "timeline": "0_3_months", "areas": ["Demo Harbour"]}, 40, "warm"),
    # 30 + 5 = 35 → cold
    ({**UNKNOWN, "timeline": "0_3_months", "is_decision_maker": "yes"}, 35, "cold"),
    # 30 + 25 + 10 + 5 = 70 → hot (upper boundary reachable with real weights)
    ({**UNKNOWN, "timeline": "0_3_months", "financing": "pre_approved",
      "areas": ["Demo Harbour"], "is_decision_maker": "yes"}, 70, "hot"),
    # 20 + 25 + 10 + 10 = 65 → warm
    ({**UNKNOWN, "timeline": "3_6_months", "financing": "cash", "areas": ["x"],
      "viewing_requested": "yes"}, 65, "warm"),
    ({**UNKNOWN, "timeline": "12_plus_months"}, 0, "cold"),
])
def test_rubric(result, expected_score, expected_band):
    scored = score_lead(LEAD, result)
    assert (scored.score, scored.band) == (expected_score, expected_band)
    assert scored.version == SCORING_VERSION == "v1"


@pytest.mark.parametrize("score_a,score_b,expected", [(39, 40, ("cold", "warm")),
                                                      (69, 70, ("warm", "hot"))])
def test_boundaries_with_tuned_weights(score_a, score_b, expected):
    # Real weights are multiples of 5, so 39/69 are proven with a tuned weight table.
    def weights(points):
        return {**WEIGHTS, "timeline": {**WEIGHTS["timeline"], "0_3_months": points}}
    result = {**UNKNOWN, "timeline": "0_3_months"}
    a = score_lead(LEAD, result, weights(score_a))
    b = score_lead(LEAD, result, weights(score_b))
    assert (a.score, b.score) == (score_a, score_b)
    assert (a.band, b.band) == expected


@pytest.mark.parametrize("override,band", [
    ({"opt_out_requested": True, "wrong_number": True, "reached": "no"}, "do_not_contact"),
    ({"wrong_number": True, "reached": "no"}, "invalid"),
    ({"reached": "no"}, "unreached"),
    ({"reached": "unknown"}, "unreached"),
])
def test_band_precedence(override, band):
    scored = score_lead(LEAD, {**HOT, **override})
    assert scored.band == band
    assert scored.score is None


def test_currency_mismatch_is_not_comparable():
    scored = score_lead(LEAD, {**HOT, "budget_currency": "EUR"})
    assert scored.score == 80
    assert "budget: currency not directly comparable to listing (0)" in scored.reasons


def test_budget_confirmed_without_overlap_scores_five():
    scored = score_lead(LEAD, {**HOT, "budget_min": Decimal("100000"),
                               "budget_max": Decimal("200000")})
    assert scored.score == 85
    assert any(r.startswith("budget: confirmed but outside") for r in scored.reasons)


def test_budget_confirmed_and_lead_without_listing_range_scores_twenty():
    scored = score_lead(NO_RANGE_LEAD, {**HOT, "budget_currency": None})
    assert scored.score == 100


def test_all_unknown_scores_zero_with_explicit_unknown_reasons():
    scored = score_lead(LEAD, UNKNOWN)
    assert scored.score == 0 and scored.band == "cold"
    assert len(scored.reasons) == 6
    assert all("unknown" in reason for reason in scored.reasons)
    assert all(reason.endswith("(0)") for reason in scored.reasons)


def test_reasons_explain_every_factor():
    reasons = score_lead(LEAD, HOT).reasons
    prefixes = ["timeline", "financing", "budget", "area", "decision maker", "viewing requested"]
    assert [r.split(":")[0] for r in reasons] == prefixes


def test_scoring_is_deterministic():
    assert all(score_lead(LEAD, HOT) == score_lead(LEAD, HOT) for _ in range(5))
    assert score_lead(LEAD, UNKNOWN) == score_lead(dict(LEAD), dict(UNKNOWN))
