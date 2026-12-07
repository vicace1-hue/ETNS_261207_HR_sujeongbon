import csv
import io

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..audit import log_action
from ..constants import CATEGORIES, RETURN_STATUS
from ..extensions import db
from ..models import DocMessage, DocRequest, Finding, FindingResponse, ParseJob, TaxReturn, TaxYear, User, UserRole, now
from ..security import role_required
from ..services import files as filesvc
from ..services.notify import notify
from ..services.review import pending_counts, refresh_status, run_review

bp = Blueprint("hr", __name__, url_prefix="/hr")

INQUIRY_TYPES = ("DISPUTE", "COMMENT", "REINQUIRE")   # 직원이 HR에 보낸 이의 제기·의견·재문의


def selected_year():
    y = request.args.get("year", type=int)
    if y and db.session.get(TaxYear, y):
        return y
    ty = (TaxYear.query.filter_by(status="OPEN").order_by(TaxYear.year.desc()).first()
          or TaxYear.query.order_by(TaxYear.year.desc()).first())
    return ty.year if ty else None


def get_return(rid):
    tr = db.session.get(TaxReturn, rid)
    if not tr:
        abort(404)
    return tr


def guard_not_self(tr):
    """HR 담당자는 본인 연말정산 건을 처리할 수 없다 (자기 승인 금지)."""
    if tr.user_id == current_user.id:
        abort(403)


def employees():
    return (User.query.join(UserRole).filter(UserRole.role == "EMPLOYEE", User.active.is_(True))
            .order_by(User.department, User.name).all())


@bp.route("/")
@role_required("HR")
def dashboard():
    year = selected_year()
    users = employees()
    returns = {tr.user_id: tr for tr in TaxReturn.query.filter_by(tax_year=year)} if year else {}
    counts = {k: 0 for k in RETURN_STATUS}
    for u in users:
        tr = returns.get(u.id)
        counts[tr.status if tr else "NOT_STARTED"] += 1
    disputes = (Finding.query.join(TaxReturn).filter(TaxReturn.tax_year == year, Finding.status == "DISPUTED")
                .count()) if year else 0
    docs = (DocRequest.query.join(TaxReturn).filter(TaxReturn.tax_year == year, DocRequest.status == "SUBMITTED")
            .count()) if year else 0
    parse_issues = (ParseJob.query.join(TaxReturn).filter(TaxReturn.tax_year == year,
                                                          ParseJob.status != "OK").count()) if year else 0
    mismatch = TaxReturn.query.filter_by(tax_year=year, name_mismatch=True).count() if year else 0
    return render_template("hr/dashboard.html", year=year, years=TaxYear.query.order_by(TaxYear.year.desc()).all(),
                           total=len(users), counts=counts, disputes=disputes, docs=docs,
                           parse_issues=parse_issues, mismatch=mismatch)


@bp.route("/returns")
@role_required("HR")
def returns():
    year = selected_year()
    status = request.args.get("status", "")
    dept = request.args.get("dept", "")
    q = request.args.get("q", "").strip()
    rows = []
    trs = {tr.user_id: tr for tr in TaxReturn.query.filter_by(tax_year=year)} if year else {}
    for u in employees():
        tr = trs.get(u.id)
        st = tr.status if tr else "NOT_STARTED"
        if status and st != status:
            continue
        if dept and u.department != dept:
            continue
        if q and q not in u.name and q not in u.emp_no:
            continue
        fail = review = 0
        nf = nd = 0
        if tr:
            for f in tr.active_findings():
                if f.effective_result == "FAIL":
                    fail += 1
                elif f.effective_result == "REVIEW":
                    review += 1
            nf, nd = pending_counts(tr)
        rows.append(dict(user=u, tr=tr, status=st, fail=fail, review=review, nf=nf, nd=nd))
    depts = sorted({u.department for u in employees() if u.department})
    return render_template("hr/returns.html", year=year, rows=rows, status=status, dept=dept, q=q, depts=depts)


@bp.route("/returns/<int:rid>")
@role_required("HR")
def detail(rid):
    tr = get_return(rid)
    log_action("RETURN_VIEW", "tax_return", tr.id)
    db.session.commit()
    groups = {"FAIL": [], "REVIEW": [], "PASS": []}
    for f in tr.active_findings():
        groups[f.effective_result].append(f)
    nf, nd = pending_counts(tr)
    return render_template("hr/detail.html", tr=tr, groups=groups, nf=nf, nd=nd,
                           is_self=tr.user_id == current_user.id)


def _finding(fid):
    f = db.session.get(Finding, fid)
    if not f:
        abort(404)
    guard_not_self(f.tax_return)
    if f.tax_return.status == "CONFIRMED":
        abort(403)
    return f


@bp.route("/findings/<int:fid>/override", methods=["POST"])
@role_required("HR")
def override(fid):
    f = _finding(fid)
    result = request.form.get("result")
    reason = (request.form.get("reason") or "").strip()[:2000]
    if result not in ("PASS", "FAIL", "REVIEW") or not reason:
        flash("판정과 변경 사유를 입력해 주세요.", "error")
        return redirect(url_for("hr.detail", rid=f.tax_return_id) + f"#f{f.id}")
    before = f.effective_result
    f.overridden_result = None if result == f.result else result
    f.overridden_by = current_user.id
    f.override_reason = reason
    f.status = "RESOLVED" if result == "PASS" else ("ACCEPTED" if result == "FAIL" else "OPEN")
    db.session.add(FindingResponse(finding_id=f.id, author_id=current_user.id, author_role="HR",
                                   response_type="HR_OVERRIDE", message=f"{before} → {result}: {reason}"))
    log_action("FINDING_OVERRIDE", "finding", f.id, before=before, after=result)
    notify(f.tax_return.user, f"HR 담당자가 '{f.title}' 항목의 판정을 변경했습니다.", "/me/results")
    refresh_status(f.tax_return)
    db.session.commit()
    flash("판정을 변경했습니다.", "info")
    return redirect(url_for("hr.detail", rid=f.tax_return_id) + f"#f{f.id}")


@bp.route("/findings/<int:fid>/decide", methods=["POST"])
@role_required("HR")
def decide(fid):
    f = _finding(fid)
    decision = request.form.get("decision")
    message = (request.form.get("message") or "").strip()[:2000]
    if decision not in ("ACCEPT", "REJECT") or not message:
        flash("처리 결과와 직원에게 보낼 답변을 입력해 주세요.", "error")
        return redirect(url_for("hr.detail", rid=f.tax_return_id) + f"#f{f.id}")
    if decision == "ACCEPT":
        f.overridden_result = "PASS"
        f.overridden_by = current_user.id
        f.override_reason = message
        f.status = "RESOLVED"
    else:
        # 기각: 직원이 '공제 제외 동의' 또는 '재문의'를 다시 선택해야 한다
        f.status = "HR_REJECTED"
        tr = f.tax_return
        if tr.status == "SUBMITTED":
            tr.status = "WAITING_RESPONSE"
            tr.submitted_at = None
    db.session.add(FindingResponse(finding_id=f.id, author_id=current_user.id, author_role="HR",
                                   response_type="HR_" + decision, message=message))
    log_action("DISPUTE_DECIDE", "finding", f.id, decision=decision)
    if decision == "REJECT":
        notify(f.tax_return.user, f"'{f.title}' 이의 제기가 기각되었습니다. 공제 제외 동의 또는 재문의를 선택해 주세요.",
               "/me/results")
    else:
        notify(f.tax_return.user, f"'{f.title}' 항목에 HR 답변이 등록되었습니다.", "/me/results")
    refresh_status(f.tax_return)
    db.session.commit()
    flash("처리했습니다.", "info")
    return redirect(request.form.get("next") or url_for("hr.detail", rid=f.tax_return_id))


@bp.route("/docs/<int:doc_id>/review", methods=["POST"])
@role_required("HR")
def doc_review(doc_id):
    req = db.session.get(DocRequest, doc_id)
    if not req:
        abort(404)
    tr = req.tax_return
    guard_not_self(tr)
    decision = request.form.get("decision")
    reason = (request.form.get("reason") or "").strip()[:1000]
    if decision == "APPROVE":
        req.status = "APPROVED"
        db.session.add(DocMessage(doc_request_id=req.id, author_id=current_user.id, author_role="HR",
                                  kind="HR_APPROVE", message=reason or None))
        if req.sensitive:
            # 민감 증빙: 확인 기록만 남기고 파일은 즉시 삭제 (PRD 4.2.3)
            if req.dependent:
                req.dependent.disabled_verified_at = now()
                req.dependent.disabled_verified_by = current_user.id
            for f in req.live_files:
                filesvc.destroy(f, "민감 증빙 확인 후 즉시 폐기")
    elif decision == "REJECT":
        if not reason:
            flash("반려 사유를 입력해 주세요.", "error")
            return redirect(request.form.get("next") or url_for("hr.detail", rid=tr.id))
        req.status = "REJECTED"
        req.reject_reason = reason
        db.session.add(DocMessage(doc_request_id=req.id, author_id=current_user.id, author_role="HR",
                                  kind="HR_REJECT", message=reason))
        notify(tr.user, f"증빙이 반려되었습니다: {req.doc_name}. 재제출·재문의·공제 제외 동의 중 선택해 주세요.",
               "/me/docs")
        if tr.status == "SUBMITTED":
            tr.status = "WAITING_RESPONSE"
    else:
        abort(400)
    req.reviewed_by = current_user.id
    req.reviewed_at = now()
    log_action("DOC_REVIEW", "doc_request", req.id, decision=decision)
    refresh_status(tr)
    db.session.commit()
    flash("증빙을 처리했습니다.", "info")
    return redirect(request.form.get("next") or url_for("hr.detail", rid=tr.id))


@bp.route("/returns/<int:rid>/confirm", methods=["POST"])
@role_required("HR")
def confirm(rid):
    tr = get_return(rid)
    guard_not_self(tr)
    disputed = [f for f in tr.active_findings() if f.status == "DISPUTED"]
    waiting_docs = [d for d in tr.doc_requests if d.status == "SUBMITTED"]
    if tr.status != "SUBMITTED" or disputed or waiting_docs:
        flash("제출 완료 상태이고, 이의 제기와 증빙 확인이 모두 끝나야 확정할 수 있습니다.", "error")
        return redirect(url_for("hr.detail", rid=tr.id))
    tr.status = "CONFIRMED"
    tr.confirmed_at = now()
    tr.confirmed_by = current_user.id
    log_action("CONFIRM", "tax_return", tr.id)
    notify(tr.user, "연말정산 자료 검토가 확정되었습니다.", "/me/")
    db.session.commit()
    flash("검토를 확정했습니다.", "info")
    return redirect(url_for("hr.detail", rid=tr.id))


@bp.route("/returns/<int:rid>/reopen", methods=["POST"])
@role_required("HR")
def reopen(rid):
    tr = get_return(rid)
    guard_not_self(tr)
    reason = (request.form.get("reason") or "").strip()
    if not reason:
        flash("다시 열기 사유를 입력해 주세요.", "error")
        return redirect(url_for("hr.detail", rid=tr.id))
    tr.status = "UPLOADED"
    tr.confirmed_at = None
    tr.submitted_at = None
    refresh_status(tr)
    log_action("REOPEN", "tax_return", tr.id, reason=reason)
    notify(tr.user, "HR 담당자가 연말정산 자료를 수정할 수 있도록 다시 열었습니다.", "/me/")
    db.session.commit()
    flash("직원이 다시 수정할 수 있도록 열었습니다.", "info")
    return redirect(url_for("hr.detail", rid=tr.id))


@bp.route("/returns/<int:rid>/rereview", methods=["POST"])
@role_required("HR")
def rereview(rid):
    tr = get_return(rid)
    guard_not_self(tr)
    if tr.is_locked:
        flash("제출·확정된 건은 다시 열어야 재검토할 수 있습니다.", "error")
    else:
        run_review(tr)
        log_action("REREVIEW", "tax_return", tr.id)
        db.session.commit()
        flash("현재 규칙으로 다시 검토했습니다.", "info")
    return redirect(url_for("hr.detail", rid=tr.id))


@bp.route("/disputes")
@role_required("HR")
def disputes():
    """이의 제기·의견 대기열. view=history 이면 처리가 끝난(또는 직원 재선택 대기 중인) 이전 기록을 보여 준다."""
    year = selected_year()
    view = "history" if request.args.get("view") == "history" else "open"
    q = (request.args.get("q") or "").strip()
    items, history = [], []
    if year:
        base = Finding.query.join(TaxReturn).filter(TaxReturn.tax_year == year)
        items = base.filter(Finding.status == "DISPUTED").order_by(Finding.updated_at).all()
        # 직원이 이의 제기·의견·재문의를 한 번이라도 남긴 항목 중 지금 대기열에 없는 것
        history = base.filter(Finding.status != "DISPUTED",
                              Finding.responses.any(FindingResponse.response_type.in_(INQUIRY_TYPES))).all()
        history.sort(key=lambda f: f.responses[-1].created_at, reverse=True)
        if q:
            history = [f for f in history if q in f.tax_return.user.name or q in f.tax_return.user.emp_no]
    return render_template("hr/disputes.html", year=year, items=items, history=history, view=view, q=q)


@bp.route("/docs")
@role_required("HR")
def docs():
    """증빙 확인 대기열. view=history 이면 HR의 승인·반려 기록을 처리 순서대로 보여 준다."""
    year = selected_year()
    view = "history" if request.args.get("view") == "history" else "open"
    q = (request.args.get("q") or "").strip()
    result = request.args.get("result") if request.args.get("result") in ("HR_APPROVE", "HR_REJECT") else ""
    items, decisions = [], []
    if year:
        items = (DocRequest.query.join(TaxReturn).filter(TaxReturn.tax_year == year, DocRequest.status == "SUBMITTED")
                 .order_by(DocRequest.id).all())
        dq = (DocMessage.query.join(DocRequest).join(TaxReturn)
              .filter(TaxReturn.tax_year == year, DocMessage.kind.in_(("HR_APPROVE", "HR_REJECT"))))
        if result:
            dq = dq.filter(DocMessage.kind == result)
        decisions = dq.order_by(DocMessage.created_at.desc(), DocMessage.id.desc()).all()
        if q:
            decisions = [m for m in decisions
                         if q in m.request.tax_return.user.name or q in m.request.tax_return.user.emp_no]
    return render_template("hr/docs.html", year=year, items=items, decisions=decisions, view=view, q=q,
                           result=result)


@bp.route("/remind", methods=["POST"])
@role_required("HR")
def remind():
    year = selected_year()
    trs = {tr.user_id: tr for tr in TaxReturn.query.filter_by(tax_year=year)}
    n = 0
    for u in employees():
        tr = trs.get(u.id)
        if tr is None or tr.status not in ("SUBMITTED", "CONFIRMED"):
            notify(u, f"{year}년 귀속 연말정산 자료 제출을 마무리해 주세요.", "/me/")
            n += 1
    log_action("REMIND", "tax_year", year, count=n)
    db.session.commit()
    flash(f"{n}명에게 독촉 알림을 보냈습니다.", "info")
    return redirect(url_for("hr.returns", year=year))


@bp.route("/export.csv")
@role_required("HR")
def export():
    year = selected_year()
    cats = list(CATEGORIES)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["사번", "성명", "부서", "상태", "기본공제 인원(본인 포함)", "자녀세액공제 인원"]
               + [f"{CATEGORIES[c]} 공제대상액" for c in cats] + ["공제불가 건수", "확인필요 건수"])
    for tr in TaxReturn.query.filter_by(tax_year=year).all():
        findings = tr.active_findings()
        failed_items = {f.item_key for f in findings if f.item_key and f.effective_result == "FAIL"}
        failed_deps = {f.dependent_id for f in findings if f.category == "PERSONAL" and f.effective_result == "FAIL"}
        failed_child = {f.dependent_id for f in findings if f.category == "CHILD" and f.effective_result == "FAIL"}
        sums = {c: 0 for c in cats}
        for it in tr.items:
            if it.key not in failed_items:
                sums[it.category] = sums.get(it.category, 0) + it.amount
        basic = sum(1 for d in tr.dependents if (d.claim_basic or d.relation == "SELF") and d.id not in failed_deps)
        child = sum(1 for d in tr.dependents if d.claim_child_credit and d.id not in failed_child
                    and d.id not in failed_deps)
        w.writerow([tr.user.emp_no, tr.user.name, tr.user.department or "", RETURN_STATUS.get(tr.status, tr.status),
                    basic, child] + [sums[c] for c in cats]
                   + [sum(1 for f in findings if f.effective_result == "FAIL"),
                      sum(1 for f in findings if f.effective_result == "REVIEW")])
    log_action("EXPORT", "tax_year", year)
    db.session.commit()
    data = "﻿" + buf.getvalue()
    return Response(data, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=review_{year}.csv",
                             "Cache-Control": "no-store"})
