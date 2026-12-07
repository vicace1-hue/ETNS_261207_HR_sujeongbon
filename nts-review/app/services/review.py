"""DB ↔ 판정 엔진 연결: 사실관계를 모아 evaluate() 를 돌리고 결과를 findings / doc_requests 에 반영한다."""
import json

from ..constants import SUB_TYPES
from ..engine import evaluate
from ..extensions import db
from ..models import Dependent, DocRequest, Finding, Rule, TaxReturn, now
from .notify import notify


def rules_for(year):
    return [r.to_dict() for r in Rule.query.filter_by(tax_year=year, is_active=True).all()]


def _duplicates(tr):
    """사내 다른 직원이 같은 사람(HMAC 동일)을 기본공제 신청했는지."""
    dup = {}
    for d in tr.dependents:
        if not d.identity_hash or not d.claim_basic or d.relation == "SELF":
            continue
        q = (Dependent.query.join(TaxReturn)
             .filter(TaxReturn.tax_year == tr.tax_year, TaxReturn.id != tr.id,
                     Dependent.identity_hash == d.identity_hash, Dependent.claim_basic.is_(True),
                     Dependent.relation != "SELF"))
        others = [o.tax_return_id for o in q.all()]
        if others:
            dup[d.id] = others
    return dup


def build_facts(tr):
    dup = _duplicates(tr)
    return {
        "tax_year": tr.tax_year,
        "name_mismatch": tr.name_mismatch,
        "answers": tr.answers,
        "dependents": [{
            "id": d.id, "relation": d.relation, "name": d.name, "birth_date": d.birth_date,
            "income_band": d.income_band, "is_disabled": d.is_disabled,
            "disabled_verified": d.disabled_verified_at is not None,
            "claimed_by_other": d.claimed_by_other, "claim_basic": d.claim_basic or d.relation == "SELF",
            "claim_child_credit": d.claim_child_credit, "dup_other_employee": d.id in dup,
        } for d in tr.dependents],
        "items": [{
            "key": i.key, "dependent_id": i.dependent_id, "category": i.category, "sub_type": i.sub_type,
            "sub_type_label": SUB_TYPES.get(i.sub_type, ("", i.sub_type))[1],
            "amount": i.amount, "source": i.source,
        } for i in tr.items],
    }, dup


def run_review(tr: TaxReturn, cascade=True):
    if tr.is_locked:
        return
    facts, dup = build_facts(tr)
    results, docs = evaluate(facts, rules_for(tr.tax_year))

    # findings 동기화: 같은 fkey 는 응답 이력을 유지한다
    existing = {f.fkey: f for f in tr.findings}
    seen = set()
    for r in results:
        seen.add(r.fkey)
        f = existing.get(r.fkey)
        if f is None:
            f = Finding(tax_return=tr, fkey=r.fkey, status="OPEN")
            db.session.add(f)
        elif f.result != r.result or f.status == "OBSOLETE" or f.status == "CORRECTED":
            if not f.overridden_result:
                f.status = "OPEN"
        f.rule_code, f.result, f.title, f.reason = r.rule_code, r.result, r.title, r.reason
        f.legal_basis, f.impact_amount = r.legal_basis, r.impact_amount
        f.dependent_id, f.item_key, f.category = r.dependent_id, r.item_key, r.category
        if f.result == "PASS" and not f.overridden_result and f.status in ("OPEN", "CORRECTED", "HR_REJECTED"):
            f.status = "RESOLVED"
    for key, f in existing.items():
        if key not in seen:
            if f.responses:
                f.status = "OBSOLETE"
            else:
                db.session.delete(f)

    # 추가 증빙 동기화
    existing_docs = {d.dkey: d for d in tr.doc_requests}
    seen_docs = set()
    for d in docs:
        seen_docs.add(d.dkey)
        req = existing_docs.get(d.dkey)
        if req is None:
            req = DocRequest(tax_return=tr, dkey=d.dkey, status="REQUESTED")
            db.session.add(req)
        req.doc_type, req.doc_name, req.guide = d.doc_type, d.doc_name, d.guide
        req.trigger_rule_code, req.dependent_id, req.sensitive = d.rule_code, d.dependent_id, d.sensitive
    for key, req in existing_docs.items():
        if key not in seen_docs and req.status in ("REQUESTED", "NOT_APPLICABLE") and not req.files:
            db.session.delete(req)

    tr.evaluated_at = now()
    db.session.flush()
    refresh_status(tr)
    db.session.commit()

    # 상대 직원 건도 다시 판정해서 양쪽 모두 '확인 필요'가 뜨게 한다
    if cascade:
        for other_ids in dup.values():
            for oid in other_ids:
                other = db.session.get(TaxReturn, oid)
                if other and not other.is_locked:
                    run_review(other, cascade=False)


def pending_counts(tr):
    findings = [f for f in tr.active_findings() if f.needs_response]
    docs = [d for d in tr.doc_requests if d.needs_action]
    return len(findings), len(docs)


def refresh_status(tr):
    if tr.is_locked:
        return
    if not tr.items and not tr.dependents:
        tr.status = "NOT_STARTED"
        return
    if tr.evaluated_at is None or tr.family_confirmed_at is None:
        tr.status = "UPLOADED"
        return
    nf, nd = pending_counts(tr)
    tr.status = "WAITING_RESPONSE" if (nf or nd) else "READY"


def notify_hr_of(tr, message):
    from ..models import User, UserRole
    hr_users = User.query.join(UserRole).filter(UserRole.role == "HR", User.active.is_(True)).all()
    for u in hr_users:
        if u.id != tr.user_id:
            notify(u, message, f"/hr/returns/{tr.id}")
