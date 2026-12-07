"""판정 엔진 단위 테스트 — PRD 4.6.1 판정 예시 7개 + 경계값."""
import json
from datetime import date

import pytest

from app.engine import evaluate
from app.seed_rules import RULES_2026

RULES = [dict(r, is_active=True) for r in json.loads(json.dumps(RULES_2026))]
YEAR = 2026


def dep(id, relation, born, **kw):
    d = dict(id=id, relation=relation, name=f"P{id}", birth_date=born, income_band="NONE", is_disabled=False,
             disabled_verified=False, claimed_by_other=False, claim_basic=relation != "SELF",
             claim_child_credit=False, dup_other_employee=False)
    d.update(kw)
    return d


def item(key, dep_id, category, sub_type, amount, source="NTS_PDF"):
    return dict(key=key, dependent_id=dep_id, category=category, sub_type=sub_type, amount=amount, source=source)


SELF = dep(1, "SELF", date(1985, 3, 15))


def run(deps, items=(), answers=None):
    facts = dict(tax_year=YEAR, name_mismatch=False, answers=answers or {}, dependents=[SELF] + list(deps),
                 items=list(items))
    return evaluate(facts, RULES)


def results_for(findings, dep_id=None, result=None):
    return [f for f in findings if (dep_id is None or f.dependent_id == dep_id) and (result is None or f.result == result)]


def test_father_58_basic_fail():
    f, _ = run([dep(2, "LINEAL_ASCENDANT", date(1968, 1, 1))])
    fails = results_for(f, 2, "FAIL")
    assert [x.rule_code for x in fails] == ["R-PER-ASC"]
    assert "만 58세" in fails[0].reason
    assert fails[0].impact_amount == 1500000


def test_ascendant_born_exactly_60_passes():
    f, _ = run([dep(2, "LINEAL_ASCENDANT", date(1966, 12, 31))])
    assert not results_for(f, 2, "FAIL")


def test_disabled_ascendant_exempt_from_age():
    f, _ = run([dep(2, "LINEAL_ASCENDANT", date(1970, 1, 1), is_disabled=True)])
    assert not results_for(f, 2, "FAIL")


def test_child_age_6_child_credit_fail_but_basic_ok():
    f, _ = run([dep(2, "LINEAL_DESCENDANT", date(2020, 8, 25), claim_child_credit=True)])
    fails = results_for(f, 2, "FAIL")
    assert [x.rule_code for x in fails] == ["R-CHD-AGE"]
    assert "기본공제는 그대로" in fails[0].reason
    assert any(x.rule_code == "R-PER-OK" for x in results_for(f, 2, "PASS"))


def test_child_credit_amounts():
    kids = [dep(i, "LINEAL_DESCENDANT", date(2012, 1, 1), claim_child_credit=True) for i in (2, 3, 4)]
    f, _ = run(kids)
    passes = [x for x in f if x.category == "CHILD" and x.result == "PASS"]
    assert len(passes) == 3
    assert "950,000원" in passes[0].reason   # 55만 + 40만


def test_mother_university_tuition_fail():
    f, _ = run([dep(2, "LINEAL_ASCENDANT", date(1955, 12, 12))],
               [item("2:EDUCATION:EDU_UNIV", 2, "EDUCATION", "EDU_UNIV", 2000000)])
    fails = [x for x in f if x.item_key and x.result == "FAIL"]
    assert [x.rule_code for x in fails] == ["R-EDU-01"]
    assert fails[0].impact_amount == 2000000


def test_disabled_special_education_for_ascendant_allowed():
    f, _ = run([dep(2, "LINEAL_ASCENDANT", date(1955, 12, 12), is_disabled=True)],
               [item("k", 2, "EDUCATION", "EDU_DISABLED", 1000000)])
    assert not [x for x in f if x.item_key and x.result == "FAIL"]


def test_sister_credit_card_fail():
    f, _ = run([dep(2, "SIBLING", date(1996, 5, 5), claim_basic=False)],
               [item("k", 2, "CARD", "CARD_CREDIT", 4000000)])
    assert "R-CARD-01" in [x.rule_code for x in f if x.result == "FAIL"]


def test_spouse_over_income_insurance_fail_medical_pass():
    spouse = dep(2, "SPOUSE", date(1987, 7, 20), income_band="OVER", claim_basic=False)
    f, _ = run([spouse], [item("ins", 2, "INSURANCE", "INS_GENERAL", 500000),
                          item("med", 2, "MEDICAL", "MED_GENERAL", 2300000)])
    assert [x.result for x in f if x.item_key == "ins"] == ["FAIL"]
    assert [x.result for x in f if x.item_key == "med"] == ["PASS"]


def test_missing_income_is_review():
    f, _ = run([dep(2, "SIBLING", date(2010, 1, 1), income_band=None)])
    reviews = results_for(f, 2, "REVIEW")
    assert reviews and "소득 구간" in reviews[0].reason


def test_grad_school_only_self():
    f, _ = run([dep(2, "SPOUSE", date(1987, 7, 20))],
               [item("a", 1, "EDUCATION", "EDU_GRAD", 6000000), item("b", 2, "EDUCATION", "EDU_GRAD", 3000000)])
    assert [x.result for x in f if x.item_key == "a"] == ["PASS"]
    assert "R-EDU-02" in [x.rule_code for x in f if x.item_key == "b" and x.result == "FAIL"]


def test_claimed_by_other_blocks_basic_and_medical():
    d = dep(2, "LINEAL_ASCENDANT", date(1950, 1, 1), claimed_by_other=True)
    f, _ = run([d], [item("m", 2, "MEDICAL", "MED_GENERAL", 1000000)])
    codes = [x.rule_code for x in f if x.result == "FAIL"]
    assert "R-PER-EXC" in codes and "R-MED-01" in codes


def test_unknown_relation_is_review():
    f, _ = run([dep(2, "UNKNOWN", date(1990, 1, 1))], [item("x", 2, "CARD", "CARD_CREDIT", 100)])
    assert [x.rule_code for x in f if x.result == "REVIEW"] == ["R-SYS-REL"]


def test_doc_requests_from_answers_disabled_and_manual():
    d = dep(2, "LINEAL_ASCENDANT", date(1950, 1, 1), is_disabled=True)
    _, docs = run([d], [item("M9", 2, "MEDICAL", "MED_GLASSES", 300000, source="MANUAL")],
                  answers={"extra_education": True, "extra_donation": True})
    types = sorted(x.doc_type for x in docs)
    assert types == ["DISABLED_CERT", "DONATION_RECEIPT", "EDU_CERT", "MANUAL_PROOF"]
    assert next(x for x in docs if x.doc_type == "DISABLED_CERT").sensitive


@pytest.mark.parametrize("born,expected_fail", [(date(2006, 1, 1), False), (date(2005, 12, 31), True)])
def test_descendant_age_20_boundary(born, expected_fail):
    f, _ = run([dep(2, "LINEAL_DESCENDANT", born)])
    assert bool(results_for(f, 2, "FAIL")) is expected_fail


# ---- 맞벌이 배우자와 중복 인적공제 확인
def _spdup(findings):
    return [x for x in findings if x.rule_code == "R-PER-SPDUP"]


def test_spouse_working_without_confirm_needs_review():
    kids = [dep(2, "LINEAL_DESCENDANT", date(2015, 1, 1), claim_child_credit=True)]
    f, _ = run(kids, answers={"spouse_working": True})
    s = _spdup(f)
    assert len(s) == 1 and s[0].result == "REVIEW" and "P2" in s[0].reason


def test_spouse_working_confirmed_passes():
    kids = [dep(2, "LINEAL_DESCENDANT", date(2015, 1, 1))]
    f, _ = run(kids, answers={"spouse_working": True, "spouse_no_dup_confirmed": True})
    s = _spdup(f)
    assert len(s) == 1 and s[0].result == "PASS"


def test_spouse_dup_check_skipped_when_not_needed():
    kids = [dep(2, "LINEAL_DESCENDANT", date(2015, 1, 1))]
    assert not _spdup(run(kids, answers={"spouse_working": False})[0])        # 외벌이
    assert not _spdup(run([], answers={"spouse_working": True})[0])           # 공제받는 가족 없음
    spouse_only = [dep(2, "SPOUSE", date(1986, 1, 1))]
    assert not _spdup(run(spouse_only, answers={"spouse_working": True})[0])  # 배우자 본인은 대상 아님
