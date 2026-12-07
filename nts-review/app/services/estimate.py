"""불공제 시 세액 영향 추정 (직원 안내용 참고치).

판정 엔진의 Finding.impact_amount(공제에서 빠지는 금액)를 해당 연도 TAX_ESTIMATE 규칙으로
'늘어나는 세금(지방소득세 포함)' 추정치로 바꾼다. 판정·제출 상태에는 전혀 관여하지 않는다.

- kind=deduction(소득공제): 세금 증가 ≈ 금액 × ratio × 한계세율
- kind=credit(세액공제):   세금 증가 ≈ min(금액, cap) × ratio
- upper_bound=True 이면 총급여 기준 문턱·한도 때문에 실제로는 더 적을 수 있어 '최대'로 표시한다.
"""
from ..models import Rule

DISCLAIMER = ("참고용 추정치입니다. 실제 세액은 총급여, 다른 공제 항목, 결정세액 한도 등에 따라 달라지며 "
              "이미 낼 세금이 없으면 영향이 없을 수도 있습니다.")


def estimate_rule(year):
    r = Rule.query.filter_by(tax_year=year, rule_type="TAX_ESTIMATE", is_active=True).first()
    return r.params if r else None


def salary_band(params, answers):
    bands = params.get("salary_bands") or []
    chosen = (answers or {}).get("salary_band")
    band = next((b for b in bands if b.get("key") == chosen), None)
    is_default = band is None
    if band is None:
        band = next((b for b in bands if b.get("key") == params.get("default_band")), bands[0] if bands else None)
    return band, is_default


def _method(params, category, item_key):
    sub = item_key.split(":")[2] if item_key and item_key.count(":") >= 2 else None
    base = (params.get("methods") or {}).get(category)
    over = (params.get("sub_types") or {}).get(sub) if sub else None
    if base is None and over is None:
        return None
    return {**(base or {}), **(over or {})}


def _round100(v):
    return int(round(v / 100.0)) * 100


def estimate_one(params, rate, category, item_key, amount):
    """반환: dict 또는 None(추정 불가)."""
    if not amount or amount <= 0:
        return None
    m = _method(params, category, item_key)
    if not m:
        return None
    local = 1 + float(params.get("local_tax_rate", 0))
    ratio = float(m.get("ratio", 1))
    if m.get("kind") == "credit":
        basis = min(amount, m["cap"]) if m.get("cap") else amount
        deduction = None
        tax = basis * ratio
    else:
        deduction = amount * ratio
        tax = deduction * rate
    return {
        "kind": m.get("kind", "deduction"),
        "deduction": int(deduction) if deduction is not None else None,
        "tax": _round100(tax * local),
        "upper_bound": bool(m.get("upper_bound")),
        "note": m.get("note", ""),
    }


def _dedupe_key(f):
    return f.item_key or f"{f.category}:{f.dependent_id}"


def estimate_for_return(tr, findings):
    """findings 중 '공제 불가(FAIL)'에 대한 추정치.

    반환: {"by_id": {finding_id: est}, "total": int, "total_upper": bool, "band": {...}, "band_default": bool,
           "bands": [...], "disclaimer": str}  또는 규칙이 없으면 None
    """
    params = estimate_rule(tr.tax_year)
    if not params:
        return None
    band, is_default = salary_band(params, tr.answers)
    rate = float(band.get("rate", 0)) if band else 0.0
    by_id, counted = {}, {}
    for f in findings:
        if f.effective_result != "FAIL" or not f.impact_amount:
            continue
        est = estimate_one(params, rate, f.category, f.item_key, f.impact_amount)
        if est is None:
            continue
        by_id[f.id] = est
        key = _dedupe_key(f)   # 같은 항목이 여러 규칙에 걸려도 합계에는 한 번만
        if key not in counted or counted[key]["tax"] < est["tax"]:
            counted[key] = est
    return {
        "by_id": by_id,
        "total": sum(e["tax"] for e in counted.values()),
        "total_upper": any(e["upper_bound"] for e in counted.values()),
        "band": band, "band_default": is_default,
        "bands": params.get("salary_bands") or [],
        "disclaimer": DISCLAIMER,
    }
