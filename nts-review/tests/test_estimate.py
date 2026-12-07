"""불공제 시 세액 영향 추정 테스트."""
from app.seed_rules import RULES_2026
from app.services.estimate import estimate_for_return, estimate_one

from .conftest import login  # noqa: F401
from .test_flow import full_flow, get_tr

P = next(r for r in RULES_2026 if r["code"] == "R-EST-TAX")["params"]


def test_deduction_uses_marginal_rate_and_local_tax():
    e = estimate_one(P, 0.15, "PERSONAL", None, 1_500_000)
    assert e["kind"] == "deduction" and e["deduction"] == 1_500_000
    assert e["tax"] == 247_500          # 150만 × 15% × 1.1
    assert not e["upper_bound"]


def test_credit_ignores_rate_and_applies_cap():
    e1 = estimate_one(P, 0.06, "INSURANCE", "5:INSURANCE:INS_GENERAL", 2_000_000)
    e2 = estimate_one(P, 0.38, "INSURANCE", "5:INSURANCE:INS_GENERAL", 2_000_000)
    assert e1["tax"] == e2["tax"] == 132_000   # min(200만,100만) × 12% × 1.1
    child = estimate_one(P, 0.15, "CHILD", None, 250_000)
    assert child["tax"] == 275_000


def test_sub_type_override_and_upper_bound():
    e = estimate_one(P, 0.15, "INSURANCE", "5:INSURANCE:INS_DISABLED", 1_000_000)
    assert e["tax"] == 165_000                 # 장애인전용 15%
    card = estimate_one(P, 0.15, "CARD", "7:CARD:CARD_CREDIT", 3_000_000)
    assert card["upper_bound"] and card["note"]
    assert estimate_one(P, 0.15, "UNKNOWN_CAT", None, 1000) is None
    assert estimate_one(P, 0.15, "PERSONAL", None, 0) is None


def test_results_page_shows_estimate_and_band_changes_it(app, client):
    full_flow(app, client)
    html = client.get("/me/results").get_data(as_text=True)
    assert "세액 영향" in html and "늘어날 수 있습니다" in html
    assert "기본값 적용" in html and "세율 15%" in html
    with app.app_context():
        tr = get_tr(app)
        fails = [f for f in tr.active_findings() if f.effective_result == "FAIL"]
        before = estimate_for_return(tr, fails)
        basic = next(f for f in fails if f.rule_code == "R-PER-ASC")
        assert before["by_id"][basic.id]["tax"] == 247_500
        status_before = tr.status

    r = client.post("/me/estimate-band", data={"salary_band": "S3"}, follow_redirects=True)
    assert "세율 24%" in r.get_data(as_text=True)
    with app.app_context():
        tr = get_tr(app)
        fails = [f for f in tr.active_findings() if f.effective_result == "FAIL"]
        after = estimate_for_return(tr, fails)
        assert after["by_id"][basic.id]["tax"] == 396_000   # 150만 × 24% × 1.1
        assert after["total"] > before["total"]
        assert tr.status == status_before                   # 판정·상태에는 영향 없음

    client.post("/me/estimate-band", data={"salary_band": "BOGUS"})
    with app.app_context():
        assert "salary_band" not in get_tr(app).answers
