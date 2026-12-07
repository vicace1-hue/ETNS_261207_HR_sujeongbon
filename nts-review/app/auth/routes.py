from datetime import timedelta

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash, generate_password_hash

from ..audit import log_action
from ..extensions import db
from ..models import User, now
from ..security import PASSWORD_HELP, password_ok

bp = Blueprint("auth", __name__)

# 존재하지 않는 사번에도 같은 시간을 쓰도록 하는 더미 해시
_DUMMY_HASH = generate_password_hash("dummy-password-for-timing")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    if request.method == "POST":
        emp_no = request.form.get("emp_no", "").strip()
        password = request.form.get("password", "")
        user = User.query.filter_by(emp_no=emp_no).first()
        cfg = current_app.config
        if cfg["PASSWORDLESS_LOGIN"]:
            # 테스트 모드: 사번만 확인한다
            if not user or not user.active:
                log_action("LOGIN", "user", None, result="FAIL")
                db.session.commit()
                flash("등록되지 않은 사번입니다.", "error")
                return render_template("auth/login.html"), 401
            session.clear()
            login_user(user)
            session.permanent = True
            log_action("LOGIN", "user", user.id, user_id=user.id, mode="passwordless")
            db.session.commit()
            return redirect(url_for("index"))
        if user and user.locked_until and user.locked_until > now():
            log_action("LOGIN", "user", user.id, result="LOCKED", user_id=user.id)
            db.session.commit()
            flash("로그인 실패가 반복되어 계정이 잠겼습니다. 잠시 후 다시 시도하거나 HR 담당자에게 문의하세요.", "error")
            return render_template("auth/login.html"), 403
        ok = check_password_hash(user.password_hash if user else _DUMMY_HASH, password)
        if not user or not ok or not user.active:
            if user:
                user.failed_login_count += 1
                if user.failed_login_count >= cfg["LOGIN_MAX_FAILURES"]:
                    user.locked_until = now() + timedelta(minutes=cfg["LOGIN_LOCK_MINUTES"])
                    user.failed_login_count = 0
            log_action("LOGIN", "user", user.id if user else None, result="FAIL",
                       user_id=user.id if user else None)
            db.session.commit()
            flash("사번 또는 비밀번호가 올바르지 않습니다.", "error")
            return render_template("auth/login.html"), 401
        user.failed_login_count = 0
        user.locked_until = None
        session.clear()
        login_user(user)
        session.permanent = True
        log_action("LOGIN", "user", user.id, user_id=user.id)
        db.session.commit()
        return redirect(url_for("index"))
    return render_template("auth/login.html")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    log_action("LOGOUT", "user", current_user.id)
    db.session.commit()
    logout_user()
    session.clear()
    flash("로그아웃했습니다.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    if current_app.config["PASSWORDLESS_LOGIN"]:
        flash("테스트 모드에서는 비밀번호를 사용하지 않습니다.", "info")
        return redirect(url_for("index"))
    if request.method == "POST":
        current = request.form.get("current", "")
        new = request.form.get("new", "")
        confirm = request.form.get("confirm", "")
        if not check_password_hash(current_user.password_hash, current):
            flash("현재 비밀번호가 올바르지 않습니다.", "error")
        elif new != confirm:
            flash("새 비밀번호가 서로 다릅니다.", "error")
        elif new == current:
            flash("현재 비밀번호와 다른 비밀번호를 사용하세요.", "error")
        elif not password_ok(new):
            flash(f"비밀번호 규칙: {PASSWORD_HELP}", "error")
        else:
            current_user.password_hash = generate_password_hash(new)
            current_user.must_change_pw = False
            log_action("PASSWORD_CHANGE", "user", current_user.id)
            db.session.commit()
            flash("비밀번호를 변경했습니다.", "info")
            return redirect(url_for("index"))
    return render_template("auth/change_password.html", help=PASSWORD_HELP)
