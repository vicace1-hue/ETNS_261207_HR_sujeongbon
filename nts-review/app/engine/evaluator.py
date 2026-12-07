"""공제 규칙 판정 엔진 (순수 함수, DB·Flask 의존 없음).

evaluate(facts, rules) -> (findings, doc_requirements)

facts = {
  "tax_year": 2026,
  "name_mismatch": False,
  "answers": {"extra_education": True, ...},
  "dependents": [{"id", "relation", "name", "birth_date", "income_band", "is_disabled",
                  "disabled_verified", "claimed_by_other", "claim_basic", "claim_child_credit",
                  "dup_other_employee"}],
  "items": [{"key", "dependent_id", "category", "sub_type", "amount", "source"}],
}
rules = [{"code", "category", "rule_type", "title", "params", "message_template", "legal_basis"}]

나이는 '귀속연도 - 출생연도'로 계산한다. 연말(12/31) 기준 만 나이와 같고, 소득세법의
'과세기간 중 해당 나이에 해당하는 날이 있으면 공제' 원칙(20세 이하 / 60세 이상 판정)과도 일치한다.
"""
from collections import defaultdict
from dataclasses import dataclass, field

RELATION_LABEL = {
    "SELF": "본인", "SPOUSE": "배우자", "LINEAL_ASCENDANT": "직계존속", "LINEAL_DESCENDANT": "직계비속",
    "SIBLING": "형제자매", "FOSTER": "위탁아동", "OTHER": "기타", "UNKNOWN": "관계 미지정",
}
CHILD_RELATIONS = {"LINEAL_DESCENDANT", "FOSTER"}


@dataclass
class Finding:
    fkey: str
    rule_code: str
    result: str                  # PASS / FAIL / REVIEW
    title: str
    reason: str
    legal_basis: str = ""
    impact_amount: int = 0
    dependent_id: int | None = None
    item_key: str | None = None
    category: str | None = None


@dataclass
class DocRequirement:
    dkey: str
    rule_code: str
    doc_type: str
    doc_name: str
    guide: str = ""
    dependent_id: int | None = None
    sensitive: bool = False


@dataclass
class _Ctx:
    tax_year: int
    rules: list
    income_rule: dict | None = None
    amounts: dict = field(default_factory=dict)


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _fmt(template, **values):
    return (template or "").format_map(_SafeDict(**values))


def _won(v):
    return f"{int(v):,}원"


def age_of(dep, tax_year):
    b = dep.get("birth_date")
    return tax_year - b.year if b else None


def _income_ok(dep):
    band = dep.get("income_band")
    if band in ("NONE", "WAGE_UNDER", "UNDER"):
        return True
    if band == "OVER":
        return False
    return None


def _rules(ctx, rule_type):
    return [r for r in ctx.rules if r["rule_type"] == rule_type]


def _rule_by_code(ctx, code):
    return next((r for r in ctx.rules if r["code"] == code), None)


def _msg(rule, dep, ctx, **extra):
    p = rule["params"]
    values = dict(
        name=dep.get("name", "") if dep else "",
        relation=RELATION_LABEL.get(dep.get("relation"), "") if dep else "",
        age=age_of(dep, ctx.tax_year) if dep else "",
        year=ctx.tax_year,
        min_age=p.get("min_age", ""), max_age=p.get("max_age", ""), or_min_age=p.get("or_min_age", ""),
        income_limit=_won(ctx.income_rule["params"].get("income_limit", 0)) if ctx.income_rule else "",
        wage_only_limit=_won(ctx.income_rule["params"].get("wage_only_limit", 0)) if ctx.income_rule else "",
    )
    values.update(extra)
    return _fmt(rule.get("message_template") or rule["title"], **values)


# ---------------------------------------------------------------- 기본공제 요건

def _age_violation(dep, rule, tax_year):
    """나이 요건 위반이면 True, 충족이면 False, 판단 불가면 None."""
    p = rule["params"]
    if dep.get("is_disabled") and p.get("disabled_exempt"):
        return False
    age = age_of(dep, tax_year)
    if age is None:
        return None
    ok_min = "min_age" not in p or age >= p["min_age"]
    ok_max = "max_age" not in p or age <= p["max_age"]
    if "or_min_age" in p:
        return not (ok_max or age >= p["or_min_age"])
    return not (ok_min and ok_max)


def basic_status(dep, ctx):
    """기본공제 요건 판정. 반환: (True/False/None, [(rule, kind)])  kind: FAIL/REVIEW"""
    rel = dep.get("relation")
    problems = []
    if rel == "SELF":
        return True, problems
    if rel in (None, "UNKNOWN"):
        return None, [(None, "NO_RELATION")]
    if dep.get("claimed_by_other"):
        rule = next((r for r in _rules(ctx, "EXCLUSIVE") if r["params"].get("type") == "claimed_by_other"), None)
        if rule:
            problems.append((rule, "FAIL"))
    if rel != "SPOUSE":
        for rule in _rules(ctx, "AGE_LIMIT"):
            p = rule["params"]
            if p.get("applies_to") != "BASIC" or rel not in p.get("relations", []):
                continue
            v = _age_violation(dep, rule, ctx.tax_year)
            if v is None:
                problems.append((rule, "REVIEW_AGE"))
            elif v:
                problems.append((rule, "FAIL"))
    inc = _income_ok(dep)
    if ctx.income_rule:
        if inc is False:
            problems.append((ctx.income_rule, "FAIL"))
        elif inc is None:
            problems.append((ctx.income_rule, "REVIEW"))
    if any(k == "FAIL" for _, k in problems):
        return False, problems
    if problems:
        return None, problems
    return True, problems


def _income_status(dep, ctx):
    """나이와 무관하게 소득 요건만 보는 항목(교육비·신용카드·기부금 등)."""
    if dep.get("relation") == "SELF":
        return True
    return _income_ok(dep)


# ---------------------------------------------------------------- 메인

def evaluate(facts, rules):
    rules = [r for r in rules if r.get("is_active", True)]
    ctx = _Ctx(tax_year=facts["tax_year"], rules=rules)
    ctx.income_rule = next(iter(_rules(ctx, "INCOME_LIMIT")), None)
    for r in _rules(ctx, "AMOUNT_TABLE"):
        ctx.amounts[r["params"].get("table")] = r

    deps = {d["id"]: d for d in facts["dependents"]}
    findings: list[Finding] = []
    docs: list[DocRequirement] = []
    basic_cache = {d_id: basic_status(d, ctx) for d_id, d in deps.items()}

    # 0) 시스템 확인 사항
    if facts.get("name_mismatch"):
        findings.append(Finding("SYS:NAME", "R-SYS-NAME", "REVIEW", "자료 성명 불일치",
                                "업로드한 간소화 자료의 근로자 성명이 로그인한 사용자와 다릅니다. HR 담당자가 확인합니다."))

    basic_amount = 0
    amt_rule = ctx.amounts.get("basic")
    if amt_rule:
        basic_amount = int(amt_rule["params"].get("per_person", 0))

    # 1) 기본공제
    for d in deps.values():
        if d.get("relation") in (None, "UNKNOWN") and (d.get("claim_basic") or _has_items(facts, d["id"])):
            findings.append(Finding(f"REL:{d['id']}", "R-SYS-REL", "REVIEW", "가족 관계 미지정",
                                    f"{d['name']}님과의 관계를 부양가족 화면에서 선택해 주세요.",
                                    dependent_id=d["id"]))
            continue
        if not d.get("claim_basic") or d.get("relation") == "SELF":
            continue
        status, problems = basic_cache[d["id"]]
        if status is True:
            findings.append(Finding(f"BASIC:{d['id']}", "R-PER-OK", "PASS", "기본공제",
                                    f"{d['name']}님({RELATION_LABEL[d['relation']]})은 기본공제 요건을 충족합니다.",
                                    dependent_id=d["id"], category="PERSONAL"))
        for rule, kind in problems:
            if kind == "FAIL":
                findings.append(Finding(f"BASIC:{d['id']}:{rule['code']}", rule["code"], "FAIL", rule["title"],
                                        _msg(rule, d, ctx), rule.get("legal_basis", ""), basic_amount,
                                        dependent_id=d["id"], category="PERSONAL"))
            elif kind == "REVIEW":
                findings.append(Finding(f"BASIC:{d['id']}:INCOME?", rule["code"], "REVIEW", "소득 정보 필요",
                                        f"{d['name']}님의 {ctx.tax_year}년 소득 구간을 부양가족 화면에서 선택해 주세요.",
                                        rule.get("legal_basis", ""), dependent_id=d["id"], category="PERSONAL"))
            elif kind == "REVIEW_AGE":
                findings.append(Finding(f"BASIC:{d['id']}:AGE?", rule["code"], "REVIEW", "생년월일 필요",
                                        f"{d['name']}님의 생년월일을 확인할 수 없습니다. 부양가족 화면에서 입력해 주세요.",
                                        dependent_id=d["id"], category="PERSONAL"))
        if d.get("dup_other_employee"):
            rule = _rule_by_code(ctx, "R-PER-DUP")
            findings.append(Finding(f"DUP:{d['id']}", "R-PER-DUP", "REVIEW", "사내 중복공제 의심",
                                    _msg(rule, d, ctx) if rule else
                                    f"{d['name']}님을 사내 다른 직원도 기본공제 대상으로 신청했습니다.",
                                    dependent_id=d["id"], category="PERSONAL"))

    # 1-0) 맞벌이 배우자와 중복 인적공제 확인
    answers = facts.get("answers", {})
    for rule in _rules(ctx, "EXCLUSIVE"):
        p = rule["params"]
        if p.get("type") != "spouse_dup_confirm" or not answers.get(p.get("question")):
            continue
        claimed = [d for d in deps.values()
                   if d.get("relation") not in ("SELF", "SPOUSE", None, "UNKNOWN")
                   and (d.get("claim_basic") or d.get("claim_child_credit"))]
        if not claimed:
            continue
        names = ", ".join(d["name"] for d in claimed)
        if answers.get(p.get("confirm")):
            findings.append(Finding("SPDUP", rule["code"], "PASS", rule["title"],
                                    f"배우자와 같은 부양가족({names})을 중복으로 인적공제받지 않는 것을 확인했습니다.",
                                    rule.get("legal_basis", ""), category="PERSONAL"))
        else:
            findings.append(Finding("SPDUP", rule["code"], "REVIEW", rule["title"],
                                    _msg(rule, None, ctx, names=names), rule.get("legal_basis", ""),
                                    category="PERSONAL"))

    # 1-1) 경로우대 등 추가공제 안내
    for rule in _rules(ctx, "AGE_LIMIT"):
        if rule["params"].get("applies_to") != "SENIOR":
            continue
        for d in deps.values():
            if d.get("claim_basic") and basic_cache[d["id"]][0] is True:
                a = age_of(d, ctx.tax_year)
                if a is not None and a >= rule["params"].get("min_age", 70):
                    findings.append(Finding(f"SENIOR:{d['id']}", rule["code"], "PASS", rule["title"],
                                            _msg(rule, d, ctx), rule.get("legal_basis", ""),
                                            dependent_id=d["id"], category="PERSONAL"))

    # 2) 자녀세액공제
    child_rule = next((r for r in _rules(ctx, "AGE_LIMIT") if r["params"].get("applies_to") == "CHILD_CREDIT"), None)
    child_claims = [d for d in deps.values() if d.get("claim_child_credit")]
    eligible, failing = [], []
    for d in child_claims:
        reasons = []
        if d.get("relation") not in CHILD_RELATIONS:
            reasons.append(("R-CHD-REL", "자녀세액공제 대상 아님",
                            f"{d['name']}님은 자녀·위탁아동이 아니어서 자녀세액공제를 받을 수 없습니다.", ""))
        if not d.get("claim_basic") or basic_cache[d["id"]][0] is False:
            reasons.append(("R-CHD-BASIC", "기본공제 대상 자녀만 가능",
                            f"자녀세액공제는 기본공제를 받는 자녀만 받을 수 있습니다. ({d['name']})", ""))
        if child_rule:
            if _age_violation(d, child_rule, ctx.tax_year):
                reasons.append((child_rule["code"], child_rule["title"], _msg(child_rule, d, ctx),
                                child_rule.get("legal_basis", "")))
        (failing if reasons else eligible).append((d, reasons))

    table = ctx.amounts.get("child_credit")

    def credit(n):
        if not table or n <= 0:
            return 0
        p = table["params"]
        by = {int(k): v for k, v in p.get("by_count", {}).items()}
        top = max(by) if by else 0
        if n <= top:
            return by.get(n, 0)
        return by.get(top, 0) + (n - top) * p.get("extra_per_child", 0)

    n_ok = len(eligible)
    for d, _ in eligible:
        findings.append(Finding(f"CHILD:{d['id']}", child_rule["code"] if child_rule else "R-CHD", "PASS",
                                "자녀세액공제", f"{d['name']}님은 자녀세액공제 대상입니다. "
                                f"(대상 자녀 {n_ok}명 기준 예상 공제액 {_won(credit(n_ok))})",
                                dependent_id=d["id"], category="CHILD"))
    marginal = credit(n_ok + 1) - credit(n_ok)
    for d, reasons in failing:
        for code, title, reason, basis in reasons:
            findings.append(Finding(f"CHILD:{d['id']}:{code}", code, "FAIL", title, reason, basis, marginal,
                                    dependent_id=d["id"], category="CHILD"))

    # 3) 공제 항목별 판정
    item_rules = _rules(ctx, "ELIGIBLE_RELATION")
    dup_rule = next((r for r in _rules(ctx, "EXCLUSIVE") if r["params"].get("type") == "manual_duplicate"), None)
    seen_items = {}          # (가족, 세부유형) -> 먼저 나온 항목 (간소화 자료 항목이 먼저 오도록 정렬)
    housing_issues = _housing_ownership_issues(ctx, facts, deps)
    ordered = sorted(facts["items"], key=lambda i: i.get("source") == "MANUAL")
    for it in ordered:
        d = deps.get(it["dependent_id"])
        if d is None:
            continue
        if d.get("relation") in (None, "UNKNOWN"):
            continue  # 관계 미지정 REVIEW 로 이미 안내
        issues = []
        for rule in item_rules:
            p = rule["params"]
            if p.get("category") != it["category"]:
                continue
            if p.get("sub_types") and it["sub_type"] not in p["sub_types"]:
                continue
            if it["sub_type"] in p.get("except_sub_types", []):
                continue
            rel = d.get("relation")
            if p.get("allowed_relations") and rel not in p["allowed_relations"]:
                issues.append((rule, "FAIL"))
                continue
            if rel in p.get("excluded_relations", []):
                issues.append((rule, "FAIL"))
                continue
            if p.get("fail_if_claimed_by_other") and d.get("claimed_by_other") and rel != "SELF":
                issues.append((rule, "FAIL"))
                continue
            req = p.get("requires", "none")
            if rel == "SELF" or req == "none":
                continue
            if req == "basic":
                if not d.get("claim_basic"):
                    issues.append((rule, "FAIL_NOT_CLAIMED"))
                    continue
                st = basic_cache[d["id"]][0]
            else:  # income
                st = _income_status(d, ctx)
            if st is False:
                issues.append((rule, "FAIL"))
            elif st is None:
                issues.append((rule, "REVIEW"))

        label = f"{d['name']} · {it.get('sub_type_label', it['sub_type'])}"
        slot = (it["dependent_id"], it["sub_type"])
        first = seen_items.setdefault(slot, it)
        if dup_rule and it.get("source") == "MANUAL" and first is not it:
            src = "간소화 자료" if first.get("source") != "MANUAL" else "먼저 직접 추가한 항목"
            findings.append(Finding(f"ITEM:{it['key']}:{dup_rule['code']}", dup_rule["code"], "REVIEW", dup_rule["title"],
                                    _msg(dup_rule, d, ctx, amount=_won(it["amount"]), item=label, source=src,
                                         existing=_won(first["amount"])),
                                    dup_rule.get("legal_basis", ""), 0, d["id"], it["key"], it["category"]))
            issues.append((dup_rule, "DUP"))
        for code, result, title, reason, basis in housing_issues.get(it["key"], []):
            findings.append(Finding(f"ITEM:{it['key']}:{code}", code, result, title, reason, basis,
                                    it["amount"] if result == "FAIL" else 0, d["id"], it["key"], it["category"]))
            issues.append((None, "HOUSING_OWN"))
        if not issues:
            findings.append(Finding(f"ITEM:{it['key']}", "R-ITEM-OK", "PASS", "공제 항목",
                                    f"{label} {_won(it['amount'])} 공제 가능",
                                    dependent_id=d["id"], item_key=it["key"], category=it["category"]))
        for rule, kind in issues:
            if kind == "FAIL":
                findings.append(Finding(f"ITEM:{it['key']}:{rule['code']}", rule["code"], "FAIL", rule["title"],
                                        _msg(rule, d, ctx, amount=_won(it["amount"])), rule.get("legal_basis", ""),
                                        it["amount"], d["id"], it["key"], it["category"]))
            elif kind in ("DUP", "HOUSING_OWN"):
                continue   # 위에서 이미 안내
            elif kind == "FAIL_NOT_CLAIMED":
                findings.append(Finding(f"ITEM:{it['key']}:{rule['code']}:NC", rule["code"], "FAIL", rule["title"],
                                        f"{d['name']}님은 기본공제를 신청하지 않은 가족이어서 이 항목"
                                        f"({_won(it['amount'])})을 공제받을 수 없습니다. "
                                        f"기본공제 요건을 충족한다면 부양가족 화면에서 기본공제를 신청해 주세요.",
                                        rule.get("legal_basis", ""), it["amount"], d["id"], it["key"], it["category"]))
            else:
                findings.append(Finding(f"ITEM:{it['key']}:{rule['code']}:?", rule["code"], "REVIEW", "소득 정보 필요",
                                        f"{d['name']}님의 소득 구간을 알아야 이 항목({_won(it['amount'])})의 공제 여부를 "
                                        f"판단할 수 있습니다. 부양가족 화면에서 소득 구간을 선택해 주세요.",
                                        rule.get("legal_basis", ""), 0, d["id"], it["key"], it["category"]))

    # 4) 추가 증빙 요청
    for rule in _rules(ctx, "REQUIRE_DOC"):
        p = rule["params"]
        trig = p.get("trigger")
        base = dict(rule_code=rule["code"], doc_type=p.get("doc_type", rule["code"]),
                    doc_name=p.get("doc_name", rule["title"]), guide=rule.get("message_template", ""),
                    sensitive=bool(p.get("sensitive")))
        if trig == "answer" and answers.get(p.get("key")):
            docs.append(DocRequirement(dkey=f"{rule['code']}", **base))
        elif trig == "dependent_flag":
            for d in deps.values():
                if d.get(p.get("flag")) and d.get("claim_basic", True) and not d.get("disabled_verified"):
                    docs.append(DocRequirement(dkey=f"{rule['code']}:{d['id']}", dependent_id=d["id"],
                                               **{**base, "doc_name": f"{base['doc_name']} ({d['name']})"}))
        elif trig == "manual_item":
            for it in facts["items"]:
                if it.get("source") == "MANUAL":
                    d = deps.get(it["dependent_id"], {})
                    docs.append(DocRequirement(
                        dkey=f"{rule['code']}:{it['key']}", dependent_id=it["dependent_id"],
                        **{**base, "doc_name": f"{base['doc_name']} - {d.get('name', '')} "
                                                f"{it.get('sub_type_label', it['sub_type'])} {_won(it['amount'])}"}))
        elif trig == "item_sub_type":
            for it in facts["items"]:
                if it["sub_type"] in p.get("sub_types", []) and it.get("source") != "MANUAL":
                    d = deps.get(it["dependent_id"], {})
                    docs.append(DocRequirement(dkey=f"{rule['code']}:{it['key']}", dependent_id=it["dependent_id"],
                                               **{**base, "doc_name": f"{base['doc_name']} ({d.get('name', '')})"}))

    return findings, docs


def _housing_ownership_issues(ctx, facts, deps):
    """주택임차차입금(소득세법 제52조 제4항)과 장기주택저당차입금(제5항)이 함께 공제되지 않도록 한다.

    - 제4항: 과세기간 종료일 현재 무주택 세대의 세대주만 공제
    - 제5항: 과세기간 종료일 현재 무주택 또는 1주택 세대의 세대주, 2주택 이상이면 배제
    - 저당차입금은 그 주택을 취득하며 빌린 돈이므로 주택을 보유하면 제4항 요건(무주택)과 충돌한다.
      무주택인데 두 항목이 모두 있으면(분양권 등 예외) 저당차입금을 '공제 불가'로 두고 이의 제기로 HR이 확인한다.
    반환: {item_key: [(code, result, title, reason, legal_basis)]}
    """
    rule = next((r for r in _rules(ctx, "EXCLUSIVE") if r["params"].get("type") == "housing_ownership"), None)
    if not rule:
        return {}
    p = rule["params"]
    rent_sub, mort_sub = p.get("rent_loan_sub", "HOUSING_RENT_LOAN"), p.get("mortgage_sub", "HOUSING_MORTGAGE")
    status = facts.get("answers", {}).get(p.get("answer_key", "home_owned_yearend"))
    labels = p.get("status_labels", {})
    basis = rule.get("legal_basis", "")
    out = {}
    for d in deps.values():
        if d.get("relation") != "SELF":
            continue   # 본인 명의만 공제 가능(R-HOU-01)하므로 본인 항목만 본다
        rent = [it for it in facts["items"] if it["dependent_id"] == d["id"] and it["sub_type"] == rent_sub]
        mort = [it for it in facts["items"] if it["dependent_id"] == d["id"] and it["sub_type"] == mort_sub]
        if not rent and not mort:
            continue
        code, title = rule["code"], rule["title"]
        if status not in labels:
            for it in rent + mort:
                out.setdefault(it["key"], []).append(
                    (code, "REVIEW", "주택 보유 현황 필요", _fmt(p.get("msg_unknown", ""), year=ctx.tax_year), basis))
            continue
        st_label = labels[status]
        rent_ok = status in p.get("rent_loan_allowed", ["NONE"])
        mort_ok = status in p.get("mortgage_allowed", ["NONE", "ONE"])
        if rent and mort and rent_ok and mort_ok:
            mort_ok = False   # 둘 다 요건을 넘더라도 한 해에 하나만 인정 (무주택이면 임차차입금을 남긴다)
            for it in mort:
                out.setdefault(it["key"], []).append(
                    (code, "FAIL", title, _fmt(p.get("msg_both", ""), status=st_label, year=ctx.tax_year,
                                                amount=_won(it["amount"])), basis))
            continue
        if not rent_ok:
            for it in rent:
                out.setdefault(it["key"], []).append(
                    (code, "FAIL", "주택임차차입금 무주택 요건", _fmt(p.get("msg_rent", ""), status=st_label,
                                                              year=ctx.tax_year, amount=_won(it["amount"])), basis))
        if not mort_ok:
            for it in mort:
                out.setdefault(it["key"], []).append(
                    (code, "FAIL", "장기주택저당차입금 주택 수 요건", _fmt(p.get("msg_mortgage", ""), status=st_label,
                                                                 year=ctx.tax_year, amount=_won(it["amount"])), basis))
    return out


def _has_items(facts, dep_id):
    return any(it["dependent_id"] == dep_id for it in facts["items"])


def summarize(findings):
    out = defaultdict(int)
    for f in findings:
        out[f.result] += 1
    return dict(out)
