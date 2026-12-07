import csv
import io
import json
import secrets
from datetime import date, datetime, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.security import generate_password_hash

from ..audit import log_action
from ..constants import ROLES
from ..extensions import db
from ..models import AuditLog, Rule, RuleHistory, TaxYear, User, UserRole
from ..security import role_required

bp = Blueprint("admin", __name__, url_prefix="/admin")

RULE_TYPES = ["AGE_LIMIT", "INCOME_LIMIT", "AMOUNT_TABLE", "ELIGIBLE_RELATION", "EXCLUSIVE", "REQUIRE_DOC", "TAX_ESTIMATE"]
RULE_CATEGORIES = ["PERSONAL", "CHILD", "INSURANCE", "MEDICAL", "EDUCATION", "CARD", "DONATION", "PENSION",
                   "HOUSING", "DOC", "ESTIMATE"]


def _date(s):
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


def temp_password():
    return "Tmp!" + secrets.token_urlsafe(9)


# ------------------------------------------------------------------ 귀속연도

@bp.route("/years", methods=["GET", "POST"])
@role_required("ADMIN")
def years():
    if request.method == "POST":
        year = request.form.get("year", type=int)
        if not year or year < 2020 or year > 2100 or db.session.get(TaxYear, year):
            flash("연도를 확인해 주세요(이미 있는 연도일 수 있습니다).", "error")
            return redirect(url_for("admin.years"))
        ty = TaxYear(year=year, status="DRAFT", open_date=date(year + 1, 1, 15), due_date=date(year + 1, 2, 10),
                     file_retention_until=date(year + 1, 6, 30))
        db.session.add(ty)
        src = db.session.get(TaxYear, year - 1)
        copied = 0
        if src:
            for r in src.rules:
                db.session.add(Rule(tax_year=year, code=r.code, category=r.category, rule_type=r.rule_type,
                                    title=r.title, params_json=r.params_json, message_template=r.message_template,
                                    legal_basis=r.legal_basis, is_active=r.is_active))
                copied += 1
        log_action("YEAR_CREATE", "tax_year", year, copied_from=year - 1 if src else None, rules=copied)
        db.session.commit()
        flash(f"{year}년 귀속을 만들었습니다. 직전 연도 규칙 {copied}건을 복사했습니다. 바뀐 세법을 반영해 주세요.", "info")
        return redirect(url_for("admin.rules", year=year))
    return render_template("admin/years.html", years=TaxYear.query.order_by(TaxYear.year.desc()).all())


@bp.route("/years/<int:year>", methods=["POST"])
@role_required("ADMIN")
def year_update(year):
    ty = db.session.get(TaxYear, year) or abort(404)
    action = request.form.get("action")
    if action == "save":
        status = request.form.get("status")
        if status in ("DRAFT", "OPEN", "CLOSED"):
            ty.status = status
        ty.open_date = _date(request.form.get("open_date")) or ty.open_date
        ty.due_date = _date(request.form.get("due_date")) or ty.due_date
        ty.file_retention_until = _date(request.form.get("file_retention_until")) or ty.file_retention_until
        log_action("YEAR_UPDATE", "tax_year", year, status=ty.status)
    elif action in ("lock", "unlock"):
        reason = (request.form.get("reason") or "").strip()
        if action == "unlock" and not reason:
            flash("잠금 해제 사유를 입력해 주세요.", "error")
            return redirect(url_for("admin.years"))
        ty.rules_locked = action == "lock"
        log_action("RULES_" + action.upper(), "tax_year", year, reason=reason)
    db.session.commit()
    flash("저장했습니다.", "info")
    return redirect(url_for("admin.years"))


# ------------------------------------------------------------------ 규칙

@bp.route("/rules/<int:year>")
@role_required("ADMIN")
def rules(year):
    ty = db.session.get(TaxYear, year) or abort(404)
    return render_template("admin/rules.html", ty=ty)


@bp.route("/rules/<int:year>/edit/<int:rule_id>", methods=["GET", "POST"])
@bp.route("/rules/<int:year>/new", methods=["GET", "POST"], defaults={"rule_id": None})
@role_required("ADMIN")
def rule_edit(year, rule_id):
    ty = db.session.get(TaxYear, year) or abort(404)
    rule = db.session.get(Rule, rule_id) if rule_id else None
    if rule_id and (not rule or rule.tax_year != year):
        abort(404)
    if request.method == "POST":
        if ty.rules_locked:
            flash("규칙이 잠겨 있습니다. 귀속연도 화면에서 사유를 남기고 잠금을 해제하세요.", "error")
            return redirect(url_for("admin.rules", year=year))
        f = request.form
        reason = (f.get("reason") or "").strip()
        try:
            params = json.loads(f.get("params_json") or "{}")
            if not isinstance(params, dict):
                raise ValueError
        except ValueError:
            flash("파라미터는 JSON 객체 형식이어야 합니다.", "error")
            return render_template("admin/rule_edit.html", ty=ty, rule=rule, form=f, types=RULE_TYPES,
                                   cats=RULE_CATEGORIES)
        if not reason or not f.get("code") or not f.get("title") or f.get("rule_type") not in RULE_TYPES \
                or f.get("category") not in RULE_CATEGORIES:
            flash("코드·제목·유형·분류·변경 사유를 모두 입력해 주세요.", "error")
            return render_template("admin/rule_edit.html", ty=ty, rule=rule, form=f, types=RULE_TYPES,
                                   cats=RULE_CATEGORIES)
        before = json.dumps(rule.to_dict(), ensure_ascii=False) if rule else None
        if rule is None:
            if Rule.query.filter_by(tax_year=year, code=f["code"].strip()).first():
                flash("같은 코드의 규칙이 이미 있습니다.", "error")
                return render_template("admin/rule_edit.html", ty=ty, rule=None, form=f, types=RULE_TYPES,
                                       cats=RULE_CATEGORIES)
            rule = Rule(tax_year=year)
            db.session.add(rule)
        rule.code = f["code"].strip()
        rule.title = f["title"].strip()
        rule.rule_type = f["rule_type"]
        rule.category = f["category"]
        rule.params_json = json.dumps(params, ensure_ascii=False)
        rule.message_template = f.get("message_template", "")
        rule.legal_basis = f.get("legal_basis", "")
        rule.is_active = f.get("is_active") == "on"
        db.session.flush()
        db.session.add(RuleHistory(rule_id=rule.id, before_json=before,
                                   after_json=json.dumps(rule.to_dict(), ensure_ascii=False),
                                   changed_by=current_user.id, reason=reason))
        log_action("RULE_CHANGE", "rule", rule.id, code=rule.code, year=year)
        db.session.commit()
        flash("규칙을 저장했습니다. 진행 중인 건은 HR '다시 검토' 또는 직원 재저장 시 반영됩니다.", "info")
        return redirect(url_for("admin.rules", year=year))
    form = None
    if rule:
        form = dict(code=rule.code, title=rule.title, rule_type=rule.rule_type, category=rule.category,
                    params_json=json.dumps(rule.params, ensure_ascii=False, indent=2),
                    message_template=rule.message_template, legal_basis=rule.legal_basis,
                    is_active="on" if rule.is_active else "")
    return render_template("admin/rule_edit.html", ty=ty, rule=rule, form=form or {"is_active": "on",
                           "params_json": "{}"}, types=RULE_TYPES, cats=RULE_CATEGORIES)


# ------------------------------------------------------------------ 사용자

@bp.route("/users", methods=["GET", "POST"])
@role_required("ADMIN")
def users():
    created = []
    if request.method == "POST":
        rows = []
        if request.files.get("csv") and request.files["csv"].filename:
            text = request.files["csv"].read().decode("utf-8-sig", errors="replace")
            for r in csv.DictReader(io.StringIO(text)):
                rows.append(r)
        elif request.form.get("emp_no"):
            rows.append({"사번": request.form.get("emp_no"), "이름": request.form.get("name"),
                         "부서": request.form.get("department"), "이메일": request.form.get("email"),
                         "역할": request.form.get("roles", "EMPLOYEE")})
        for r in rows:
            emp_no = (r.get("사번") or r.get("emp_no") or "").strip()
            name = (r.get("이름") or r.get("name") or "").strip()
            if not emp_no or not name or User.query.filter_by(emp_no=emp_no).first():
                flash(f"건너뜀: {emp_no or '(사번 없음)'} (필수값 누락 또는 이미 등록됨)", "warn")
                continue
            roles = [x.strip().upper() for x in (r.get("역할") or r.get("roles") or "EMPLOYEE").replace(";", ",")
                     .split(",") if x.strip().upper() in ROLES] or ["EMPLOYEE"]
            pw = temp_password()
            u = User(emp_no=emp_no, name=name, department=(r.get("부서") or r.get("department") or "").strip(),
                     email=(r.get("이메일") or r.get("email") or "").strip(),
                     password_hash=generate_password_hash(pw), must_change_pw=True)
            u.roles = [UserRole(role=x) for x in roles]
            db.session.add(u)
            created.append((emp_no, name, pw))
        if created:
            log_action("USER_CREATE", "user", None, count=len(created))
            db.session.commit()
            flash(f"{len(created)}명을 등록했습니다. 임시 비밀번호는 이 화면에서 한 번만 표시됩니다.", "info")
    q = request.args.get("q", "").strip()
    query = User.query.order_by(User.emp_no)
    if q:
        query = query.filter((User.name.contains(q)) | (User.emp_no.contains(q)))
    return render_template("admin/users.html", users=query.all(), created=created, q=q, roles=ROLES,
                           now=datetime.now())


@bp.route("/users/<int:uid>", methods=["POST"])
@role_required("ADMIN")
def user_action(uid):
    u = db.session.get(User, uid) or abort(404)
    action = request.form.get("action")
    if action == "roles":
        roles = [r for r in request.form.getlist("roles") if r in ROLES]
        if u.id == current_user.id and "ADMIN" not in roles:
            flash("본인의 관리자 권한은 해제할 수 없습니다.", "error")
            return redirect(url_for("admin.users"))
        u.roles = [UserRole(role=r) for r in roles]
        log_action("USER_ROLES", "user", u.id, roles=roles)
        flash("권한을 변경했습니다.", "info")
    elif action == "unlock":
        u.locked_until = None
        u.failed_login_count = 0
        log_action("USER_UNLOCK", "user", u.id)
        flash("잠금을 해제했습니다.", "info")
    elif action == "reset":
        pw = temp_password()
        u.password_hash = generate_password_hash(pw)
        u.must_change_pw = True
        log_action("USER_RESET_PW", "user", u.id)
        flash(f"{u.emp_no} 임시 비밀번호: {pw} (지금 한 번만 표시됩니다)", "info")
    elif action == "toggle":
        if u.id == current_user.id:
            flash("본인 계정은 비활성화할 수 없습니다.", "error")
            return redirect(url_for("admin.users"))
        u.active = not u.active
        log_action("USER_ACTIVE", "user", u.id, active=u.active)
        flash("계정 상태를 변경했습니다.", "info")
    db.session.commit()
    return redirect(url_for("admin.users"))


# ------------------------------------------------------------------ 감사 로그

@bp.route("/audit")
@role_required("ADMIN")
def audit():
    q = AuditLog.query.order_by(AuditLog.id.desc())
    action = request.args.get("action", "").strip()
    emp = request.args.get("emp", "").strip()
    d_from = _date(request.args.get("from"))
    d_to = _date(request.args.get("to"))
    if action:
        q = q.filter(AuditLog.action == action)
    if emp:
        q = q.join(User, AuditLog.user_id == User.id).filter(User.emp_no == emp)
    if d_from:
        q = q.filter(AuditLog.occurred_at >= datetime.combine(d_from, datetime.min.time()))
    if d_to:
        q = q.filter(AuditLog.occurred_at < datetime.combine(d_to + timedelta(days=1), datetime.min.time()))
    actions = [a for (a,) in db.session.query(AuditLog.action).distinct().order_by(AuditLog.action)]
    return render_template("admin/audit.html", logs=q.limit(500).all(), actions=actions,
                           f=dict(action=action, emp=emp, **{"from": request.args.get("from", ""),
                                                              "to": request.args.get("to", "")}))
