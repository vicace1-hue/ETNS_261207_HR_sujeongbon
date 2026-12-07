import io
import json
from datetime import date

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_file,
                   url_for)
from flask_login import current_user, login_required

from ..audit import log_action
from ..constants import HOME_OWNED, HOME_OWNED_KEY, INCOME_BANDS, QUESTIONS, SPOUSE_CONFIRM_KEY, SPOUSE_WORKING_KEY, RELATIONS, SUB_TYPES, won
from ..extensions import db
from ..models import (DeductionItem, Dependent, DocFile, DocMessage, DocRequest, Finding, FindingResponse, Notification,
                      Rule, TaxReturn, TaxYear, now)
from ..security import identity_hash, role_required
from ..services import files as filesvc
from ..services.notify import notify
from ..services.estimate import estimate_for_return, estimate_rule
from ..services.review import notify_hr_of, pending_counts, refresh_status, run_review

bp = Blueprint("employee", __name__, url_prefix="/me")


def open_year():
    return TaxYear.query.filter_by(status="OPEN").order_by(TaxYear.year.desc()).first()


def my_return(create=True):
    ty = open_year()
    if ty is None:
        return None
    tr = TaxReturn.query.filter_by(user_id=current_user.id, tax_year=ty.year).first()
    if tr is None and create:
        tr = TaxReturn(user_id=current_user.id, tax_year=ty.year)
        db.session.add(tr)
        db.session.commit()
    return tr


def require_return(need_consent=True, editable=False):
    tr = my_return()
    if tr is None:
        abort(404)
    if need_consent and tr.consent_at is None:
        return tr, redirect(url_for("employee.consent"))
    if editable and tr.is_locked:
        flash("제출이 끝난 자료는 수정할 수 없습니다. 수정이 필요하면 HR 담당자에게 문의하세요.", "error")
        return tr, redirect(url_for("employee.home"))
    return tr, None


def income_band_labels(year):
    rule = Rule.query.filter_by(tax_year=year, rule_type="INCOME_LIMIT", is_active=True).first()
    p = rule.params if rule else {"income_limit": 1000000, "wage_only_limit": 5000000}
    return {k: v.format(income_limit=won(p.get("income_limit", 0)), wage_only_limit=won(p.get("wage_only_limit", 0)))
            for k, v in INCOME_BANDS.items()}


# ------------------------------------------------------------------ 홈 / 동의

@bp.route("/")
@role_required("EMPLOYEE")
def home():
    tr = my_return()
    notes = (Notification.query.filter_by(user_id=current_user.id, read_at=None)
             .order_by(Notification.id.desc()).limit(10).all())
    if tr is None:
        return render_template("employee/home.html", tr=None, ty=None, notes=notes)
    nf, nd = pending_counts(tr)
    return render_template("employee/home.html", tr=tr, ty=db.session.get(TaxYear, tr.tax_year),
                           nf=nf, nd=nd, notes=notes)


@bp.route("/notifications/read", methods=["POST"])
@role_required("EMPLOYEE", "HR", "ADMIN")
def read_notifications():
    for n in Notification.query.filter_by(user_id=current_user.id, read_at=None):
        n.read_at = now()
    db.session.commit()
    return redirect(request.referrer or url_for("index"))


@bp.route("/consent", methods=["GET", "POST"])
@role_required("EMPLOYEE")
def consent():
    tr, _ = require_return(need_consent=False)
    if request.method == "POST":
        if request.form.get("agree") != "yes":
            flash("개인정보 수집·이용에 동의해야 자료를 올릴 수 있습니다.", "error")
        else:
            tr.consent_at = now()
            log_action("CONSENT", "tax_return", tr.id)
            db.session.commit()
            return redirect(url_for("employee.upload"))
    return render_template("employee/consent.html", tr=tr)


# ------------------------------------------------------------------ 업로드 / 항목

@bp.route("/upload", methods=["GET", "POST"])
@role_required("EMPLOYEE")
def upload():
    tr, stop = require_return(editable=request.method == "POST")
    if stop:
        return stop
    if request.method == "POST":
        uploaded = [f for f in request.files.getlist("pdfs") if f and f.filename]
        if not uploaded:
            flash("PDF 파일을 선택해 주세요.", "error")
            return redirect(url_for("employee.upload"))
        password = request.form.get("pdf_password") or None
        files = [(f.filename, f.read()) for f in uploaded]
        from ..services.upload import ingest   # PDF 라이브러리는 무거워서 업로드할 때만 불러온다
        out = ingest(tr, files, password, current_app.config)
        password = None
        files.clear()
        log_action("UPLOAD", "tax_return", tr.id, result="OK" if out.ok_files else "FAIL",
                   files=len(uploaded), ok=out.ok_files, items=out.item_count, version=tr.parse_version)
        refresh_status(tr)
        db.session.commit()
        for name, msg in out.errors:
            flash(f"{name}: {msg}", "error")
        for w in out.warnings:
            flash(w, "warn")
        if out.ok_files:
            if out.item_count == 0:
                notify_hr_of(tr, f"{tr.user.name}님 간소화 자료에서 공제 항목을 찾지 못했습니다(수동 확인 필요).")
                db.session.commit()
            flash(f"{out.ok_files}개 파일에서 공제 항목 {out.item_count}건을 읽었습니다. "
                  "원본 PDF 는 저장하지 않고 폐기했습니다.", "info")
            if tr.family_confirmed_at:
                run_review(tr)
            return redirect(url_for("employee.family"))
        return redirect(url_for("employee.upload"))
    return render_template("employee/upload.html", tr=tr, job=tr.parse_jobs[0] if tr.parse_jobs else None)


@bp.route("/items", methods=["GET", "POST"])
@role_required("EMPLOYEE")
def items():
    tr, stop = require_return(editable=request.method == "POST")
    if stop:
        return stop
    if request.method == "POST":
        dep = db.session.get(Dependent, request.form.get("dependent_id", type=int) or 0)
        sub = request.form.get("sub_type", "")
        amount = request.form.get("amount", "").replace(",", "")
        if not dep or dep.tax_return_id != tr.id:
            abort(403)
        if sub not in SUB_TYPES or not amount.isdigit() or not (0 < int(amount) <= 1_000_000_000):
            flash("항목과 금액(원)을 올바르게 입력해 주세요.", "error")
            return redirect(url_for("employee.items"))
        db.session.add(DeductionItem(tax_return=tr, dependent=dep, category=SUB_TYPES[sub][0], sub_type=sub,
                                     amount=int(amount), source="MANUAL"))
        log_action("ITEM_ADD", "tax_return", tr.id, sub_type=sub)
        db.session.commit()
        if tr.family_confirmed_at:
            run_review(tr)
        flash("항목을 추가했습니다. 증빙 제출 요청이 만들어집니다.", "info")
        return redirect(url_for("employee.items"))
    return render_template("employee/items.html", tr=tr)


@bp.route("/items/<int:item_id>/delete", methods=["POST"])
@role_required("EMPLOYEE")
def delete_item(item_id):
    tr, stop = require_return(editable=True)
    if stop:
        return stop
    item = db.session.get(DeductionItem, item_id)
    if not item or item.tax_return_id != tr.id:
        abort(403)
    if item.source != "MANUAL":
        flash("간소화 자료에서 읽은 항목은 삭제할 수 없습니다.", "error")
    else:
        db.session.delete(item)
        log_action("ITEM_DELETE", "tax_return", tr.id)
        db.session.commit()
        if tr.family_confirmed_at:
            run_review(tr)
    return redirect(url_for("employee.items"))


# ------------------------------------------------------------------ 부양가족

def _parse_date(s):
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


@bp.route("/family", methods=["GET", "POST"])
@role_required("EMPLOYEE")
def family():
    tr, stop = require_return(editable=request.method == "POST")
    if stop:
        return stop
    bands = income_band_labels(tr.tax_year)
    if request.method == "POST":
        f = request.form
        errors = []
        for d in tr.dependents:
            p = f"d{d.id}_"
            rel = f.get(p + "relation", d.relation)
            if rel not in RELATIONS:
                errors.append(f"{d.name}: 관계를 확인해 주세요.")
                continue
            d.relation = rel
            if not d.from_pdf or d.birth_date is None:
                bd = _parse_date(f.get(p + "birth"))
                if bd:
                    d.birth_date = bd
                    d.identity_hash = identity_hash(d.name, bd)
            band = f.get(p + "income") or None
            d.income_band = band if band in INCOME_BANDS else None
            disabled = f.get(p + "disabled") == "on"
            if disabled != d.is_disabled:
                d.is_disabled = disabled
                d.disabled_verified_at = None
                d.disabled_verified_by = None
            d.claimed_by_other = f.get(p + "other") == "on"
            d.lives_together = f.get(p + "together") == "on"
            d.claim_basic = rel == "SELF" or f.get(p + "basic") == "on"
            d.claim_child_credit = f.get(p + "child") == "on"
        if sum(1 for d in tr.dependents if d.relation == "SELF") > 1:
            errors.append("'본인'은 한 명만 지정할 수 있습니다.")
        new_name = f.get("new_name", "").strip()
        if new_name:
            nb = _parse_date(f.get("new_birth"))
            nrel = f.get("new_relation", "UNKNOWN")
            if not nb or nrel not in RELATIONS:
                errors.append("새 가족의 생년월일과 관계를 입력해 주세요.")
            else:
                db.session.add(Dependent(tax_return=tr, name=new_name[:50], birth_date=nb, relation=nrel,
                                         identity_hash=identity_hash(new_name, nb), claim_basic=True))
        answers = tr.answers   # 질문 외 값(세액 추정용 급여 구간 등)은 유지
        answers.update({key: f.get("q_" + key) == "yes" for key, _ in QUESTIONS})
        answers[SPOUSE_CONFIRM_KEY] = answers[SPOUSE_WORKING_KEY] and f.get("q_" + SPOUSE_CONFIRM_KEY) == "yes"
        home = f.get("q_" + HOME_OWNED_KEY)
        if home in HOME_OWNED:
            answers[HOME_OWNED_KEY] = home
        else:
            answers.pop(HOME_OWNED_KEY, None)
        tr.answers_json = json.dumps(answers)
        if errors:
            db.session.rollback()
            for e in errors:
                flash(e, "error")
            return redirect(url_for("employee.family"))
        tr.family_confirmed_at = now()
        log_action("FAMILY_SAVE", "tax_return", tr.id, dependents=len(tr.dependents))
        db.session.commit()
        run_review(tr)
        flash("부양가족 정보를 저장하고 자동 검토를 마쳤습니다.", "info")
        return redirect(url_for("employee.results"))
    return render_template("employee/family.html", tr=tr, bands=bands, questions=QUESTIONS,
                           answers=tr.answers)


@bp.route("/family/<int:dep_id>/delete", methods=["POST"])
@role_required("EMPLOYEE")
def delete_dependent(dep_id):
    tr, stop = require_return(editable=True)
    if stop:
        return stop
    d = db.session.get(Dependent, dep_id)
    if not d or d.tax_return_id != tr.id:
        abort(403)
    if d.from_pdf:
        flash("간소화 자료에 있는 가족은 삭제할 수 없습니다. 기본공제 신청을 해제해 주세요.", "error")
    else:
        db.session.delete(d)
        log_action("DEPENDENT_DELETE", "tax_return", tr.id)
        db.session.commit()
        if tr.family_confirmed_at:
            run_review(tr)
    return redirect(url_for("employee.family"))


# ------------------------------------------------------------------ 검토 결과 / 응답

@bp.route("/results")
@role_required("EMPLOYEE")
def results():
    tr, stop = require_return()
    if stop:
        return stop
    if tr.evaluated_at is None:
        flash("부양가족 정보를 먼저 확인해 주세요.", "warn")
        return redirect(url_for("employee.family"))
    groups = {"FAIL": [], "REVIEW": [], "PASS": []}
    for f in tr.active_findings():
        groups[f.effective_result].append(f)
    nf, nd = pending_counts(tr)
    est = estimate_for_return(tr, groups["FAIL"])
    return render_template("employee/results.html", tr=tr, groups=groups, nf=nf, nd=nd, est=est)


@bp.route("/estimate-band", methods=["POST"])
@role_required("EMPLOYEE")
def estimate_band():
    """세액 영향 추정에 쓸 총급여 구간(선택). 판정·제출 상태에는 영향이 없어 제출 후에도 바꿀 수 있다."""
    tr, stop = require_return()
    if stop:
        return stop
    params = estimate_rule(tr.tax_year) or {}
    key = request.form.get("salary_band", "")
    valid = {b.get("key") for b in params.get("salary_bands") or []}
    answers = tr.answers
    if key in valid:
        answers["salary_band"] = key
    else:
        answers.pop("salary_band", None)
    tr.answers_json = json.dumps(answers)
    db.session.commit()
    return redirect(url_for("employee.results") + "#estimate")


@bp.route("/findings/<int:fid>/respond", methods=["POST"])
@role_required("EMPLOYEE")
def respond(fid):
    tr, stop = require_return(editable=True)
    if stop:
        return stop
    f = db.session.get(Finding, fid)
    if not f or f.tax_return_id != tr.id:
        abort(403)
    action = request.form.get("action")
    message = (request.form.get("message") or "").strip()[:2000]
    if not f.needs_response and action != "COMMENT":
        flash("이미 처리된 항목입니다.", "warn")
        return redirect(url_for("employee.results"))
    if f.status == "HR_REJECTED":
        # HR이 기각한 항목: 공제 제외 동의 또는 재문의만 가능
        if action == "ACCEPT":
            f.status = "ACCEPTED"
        elif action == "REINQUIRE":
            if not message:
                flash("재문의 내용을 입력해 주세요.", "error")
                return redirect(url_for("employee.results") + f"#f{f.id}")
            f.status = "DISPUTED"
            notify_hr_of(tr, f"{tr.user.name}님이 기각된 '{f.title}' 항목을 재문의했습니다.")
        else:
            abort(400)
    elif action == "ACCEPT" and f.effective_result == "FAIL":
        f.status = "ACCEPTED"
    elif action == "CORRECT":
        f.status = "CORRECTED"
    elif action in ("DISPUTE", "COMMENT") and f.status in ("OPEN", "CORRECTED"):
        if not message:
            flash("HR 담당자에게 전달할 내용을 입력해 주세요.", "error")
            return redirect(url_for("employee.results") + f"#f{f.id}")
        f.status = "DISPUTED"
        notify_hr_of(tr, f"{tr.user.name}님이 '{f.title}' 항목에 의견을 남겼습니다.")
    else:
        abort(400)
    db.session.add(FindingResponse(finding_id=f.id, author_id=current_user.id, author_role="EMPLOYEE",
                                   response_type=action, message=message or None))
    log_action("FINDING_RESPOND", "finding", f.id, response=action)
    refresh_status(tr)
    db.session.commit()
    if action == "CORRECT":
        flash("정보를 고친 뒤 '저장하고 다시 검토'를 누르세요.", "info")
        return redirect(url_for("employee.family"))
    return redirect(url_for("employee.results"))


# ------------------------------------------------------------------ 추가 증빙

@bp.route("/docs")
@role_required("EMPLOYEE")
def docs():
    tr, stop = require_return()
    if stop:
        return stop
    return render_template("employee/docs.html", tr=tr)


def _own_doc(tr, doc_id):
    req = db.session.get(DocRequest, doc_id)
    if not req or req.tax_return_id != tr.id:
        abort(403)
    return req


@bp.route("/docs/<int:doc_id>/upload", methods=["POST"])
@role_required("EMPLOYEE")
def doc_upload(doc_id):
    tr, stop = require_return(editable=True)
    if stop:
        return stop
    req = _own_doc(tr, doc_id)
    file = request.files.get("file")
    if not file or not file.filename:
        flash("파일을 선택해 주세요.", "error")
        return redirect(url_for("employee.docs"))
    data = file.read()
    try:
        ext = filesvc.validate_upload(file.filename, data, current_app.config["DOC_MAX_BYTES"],
                                      current_app.config["DOC_ALLOWED_EXT"])
    except filesvc.FileRejected as exc:
        flash(str(exc), "error")
        return redirect(url_for("employee.docs"))
    filesvc.store(req, ext, data)
    memo = (request.form.get("message") or "").strip()[:2000] or None
    kind = {"REJECTED": "RESUBMIT", "SUBMITTED": "ADD_FILE"}.get(req.status, "SUBMIT")
    db.session.add(DocMessage(doc_request_id=req.id, author_id=current_user.id, author_role="EMPLOYEE",
                              kind=kind, message=memo))
    req.status = "SUBMITTED"
    req.reject_reason = None
    log_action("DOC_UPLOAD", "doc_request", req.id, doc_type=req.doc_type)
    notify_hr_of(tr, f"{tr.user.name}님이 증빙을 제출했습니다: {req.doc_name}")
    refresh_status(tr)
    db.session.commit()
    flash("증빙을 제출했습니다.", "info")
    return redirect(url_for("employee.docs"))


@bp.route("/docs/<int:doc_id>/na", methods=["POST"])
@role_required("EMPLOYEE")
def doc_na(doc_id):
    tr, stop = require_return(editable=True)
    if stop:
        return stop
    req = _own_doc(tr, doc_id)
    if req.status not in ("REQUESTED", "REJECTED"):
        flash("이미 제출했거나 처리된 증빙입니다.", "warn")
        return redirect(url_for("employee.docs"))
    db.session.add(DocMessage(doc_request_id=req.id, author_id=current_user.id, author_role="EMPLOYEE",
                              kind="ACCEPT_EXCLUSION" if req.status == "REJECTED" else "NOT_APPLICABLE", message=None))
    req.status = "NOT_APPLICABLE"
    rerun = False
    if req.trigger_rule_code == "D-DISABLED" and req.dependent:
        req.dependent.is_disabled = False
        rerun = True
    elif req.trigger_rule_code == "D-MANUAL":
        key = req.dkey.split(":", 1)[1] if ":" in req.dkey else ""
        item = next((i for i in tr.items if i.key == key), None)
        if item:
            db.session.delete(item)
            rerun = True
    elif req.trigger_rule_code and req.trigger_rule_code.startswith("D-"):
        rule = Rule.query.filter_by(tax_year=tr.tax_year, code=req.trigger_rule_code).first()
        key = rule.params.get("key") if rule else None
        if key:
            answers = tr.answers
            answers[key] = False
            tr.answers_json = json.dumps(answers)
            rerun = True
    log_action("DOC_NOT_APPLICABLE", "doc_request", req.id, doc_type=req.doc_type)
    refresh_status(tr)
    db.session.commit()
    if rerun:
        run_review(tr)
    flash("'해당 없음'으로 처리했습니다. 해당 공제는 제외됩니다.", "info")
    return redirect(url_for("employee.docs"))


@bp.route("/docs/<int:doc_id>/reinquire", methods=["POST"])
@role_required("EMPLOYEE")
def doc_reinquire(doc_id):
    """반려된 증빙에 대해 새 파일 없이 HR에 다시 문의한다."""
    tr, stop = require_return(editable=True)
    if stop:
        return stop
    req = _own_doc(tr, doc_id)
    message = (request.form.get("message") or "").strip()[:2000]
    if req.status != "REJECTED":
        flash("반려된 증빙만 재문의할 수 있습니다.", "warn")
        return redirect(url_for("employee.docs"))
    if not message:
        flash("재문의 내용을 입력해 주세요.", "error")
        return redirect(url_for("employee.docs") + f"#doc{req.id}")
    db.session.add(DocMessage(doc_request_id=req.id, author_id=current_user.id, author_role="EMPLOYEE",
                              kind="REINQUIRE", message=message))
    req.status = "SUBMITTED"
    log_action("DOC_REINQUIRE", "doc_request", req.id, doc_type=req.doc_type)
    notify_hr_of(tr, f"{tr.user.name}님이 반려된 증빙을 재문의했습니다: {req.doc_name}")
    refresh_status(tr)
    db.session.commit()
    flash("HR 담당자에게 재문의했습니다.", "info")
    return redirect(url_for("employee.docs"))


# ------------------------------------------------------------------ 제출

@bp.route("/submit", methods=["POST"])
@role_required("EMPLOYEE")
def submit():
    tr, stop = require_return(editable=True)
    if stop:
        return stop
    nf, nd = pending_counts(tr)
    if tr.evaluated_at is None or nf or nd:
        flash("응답하지 않은 검토 항목이나 제출하지 않은 증빙이 있습니다.", "error")
        return redirect(url_for("employee.results"))
    if request.form.get("pledge") != "yes":
        flash("입력한 정보가 사실임을 확인해 주세요.", "error")
        return redirect(url_for("employee.results"))
    tr.status = "SUBMITTED"
    tr.submitted_at = now()
    log_action("SUBMIT", "tax_return", tr.id)
    notify_hr_of(tr, f"{tr.user.name}님이 연말정산 자료를 제출했습니다.")
    db.session.commit()
    flash("제출을 마쳤습니다. HR 담당자가 검토합니다.", "info")
    return redirect(url_for("employee.home"))


# ------------------------------------------------------------------ 파일 열람 (본인 또는 HR)

@bp.route("/files/<int:file_id>")
@login_required
def file_view(file_id):
    f = db.session.get(DocFile, file_id)
    if not f or f.deleted_at:
        abort(404)
    req = db.session.get(DocRequest, f.doc_request_id)
    tr = req.tax_return
    if not (tr.user_id == current_user.id or current_user.has_role("HR")):
        abort(403)
    data = filesvc.read(f)
    log_action("FILE_VIEW", "doc_file", f.id)
    db.session.commit()
    resp = send_file(io.BytesIO(data), mimetype=filesvc.MIME.get(f.original_ext, "application/octet-stream"),
                     download_name=f"evidence_{f.id}.{f.original_ext}", as_attachment=False)
    resp.headers["Cache-Control"] = "no-store"
    return resp
