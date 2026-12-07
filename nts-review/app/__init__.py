import logging
import os
from datetime import date

import click
from dotenv import load_dotenv
from flask import Flask, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from . import constants
from .config import Config, load_keys
from .extensions import csrf, db, login_manager
from .security import install_log_filter


@event.listens_for(Engine, "connect")
def _sqlite_pragmas(dbapi_conn, _record):
    if dbapi_conn.__class__.__module__.startswith("sqlite3"):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()


AUDIT_TRIGGERS = [
    """CREATE TRIGGER IF NOT EXISTS audit_logs_no_update BEFORE UPDATE ON audit_logs
       BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;""",
    """CREATE TRIGGER IF NOT EXISTS audit_logs_no_delete BEFORE DELETE ON audit_logs
       BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;""",
]

# PostgreSQL(Supabase)용: 같은 규칙을 트리거 함수로 건다.
AUDIT_TRIGGERS_PG = [
    """CREATE OR REPLACE FUNCTION audit_logs_append_only() RETURNS trigger AS $$
       BEGIN RAISE EXCEPTION 'audit_logs is append-only'; END; $$ LANGUAGE plpgsql""",
    "DROP TRIGGER IF EXISTS audit_logs_no_update ON audit_logs",
    """CREATE TRIGGER audit_logs_no_update BEFORE UPDATE ON audit_logs
       FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()""",
    "DROP TRIGGER IF EXISTS audit_logs_no_delete ON audit_logs",
    """CREATE TRIGGER audit_logs_no_delete BEFORE DELETE ON audit_logs
       FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()""",
]


def _database_url(app):
    """DATABASE_URL(Supabase 등 PostgreSQL)이 있으면 그것을, 없으면 instance/app.db(SQLite)를 쓴다."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return "sqlite:///" + os.path.join(app.instance_path, "app.db")
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            url = "postgresql+psycopg://" + url[len(prefix):]
    return url


def _pg_schema_ready():
    names = [t.name for t in db.metadata.sorted_tables]
    row = db.session.execute(text(
        "SELECT count(*) FILTER (WHERE rowsecurity), count(*) FROM pg_tables "
        "WHERE schemaname = current_schema() AND tablename = ANY(:names)"), {"names": names}).one()
    triggers = db.session.execute(text(
        "SELECT count(*) FROM pg_trigger WHERE tgname IN ('audit_logs_no_update', 'audit_logs_no_delete')")).scalar()
    db.session.commit()
    return row[0] == row[1] == len(names) and triggers == 2


def init_db():
    is_pg = db.engine.dialect.name == "postgresql"
    if is_pg and _pg_schema_ready():
        # 이미 준비된 DB에는 DDL을 보내지 않는다 (서버리스 콜드 스타트마다 ALTER가 겹치면 교착이 난다).
        migrate_legacy_rejections()
        backfill_doc_approvals()
        return
    try:
        if is_pg:
            # 서버리스 인스턴스 여러 개가 동시에 시작해도 스키마 생성은 한 번에 하나만 하도록 잠근다.
            db.session.execute(text("SELECT pg_advisory_xact_lock(726120701)"))
            db.metadata.create_all(bind=db.session.connection())
        else:
            db.create_all()
        for ddl in (AUDIT_TRIGGERS_PG if is_pg else AUDIT_TRIGGERS):
            db.session.execute(text(ddl))
        if is_pg:
            # Supabase는 public 스키마를 REST API(anon 키)로 노출한다. 정책 없이 RLS를 켜서 그 경로를 막는다.
            # 앱은 postgres 역할로 직접 접속하므로 영향을 받지 않는다.
            for table in db.metadata.sorted_tables:
                db.session.execute(text(f'ALTER TABLE "{table.name}" ENABLE ROW LEVEL SECURITY'))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    migrate_legacy_rejections()
    backfill_doc_approvals()


def backfill_doc_approvals():
    """예전에는 대화가 없는 증빙을 승인하면 승인 기록(DocMessage)을 남기지 않았다.
    처리 이력에 빠지지 않도록 승인자·승인 시각으로 기록을 채운다."""
    from .models import DocMessage, DocRequest

    added = 0
    for req in DocRequest.query.filter(DocRequest.status == "APPROVED", DocRequest.reviewed_by.isnot(None)).all():
        if any(m.kind == "HR_APPROVE" for m in req.messages):
            continue
        db.session.add(DocMessage(doc_request_id=req.id, author_id=req.reviewed_by, author_role="HR",
                                  kind="HR_APPROVE", message=None, created_at=req.reviewed_at))
        added += 1
    if added:
        db.session.commit()


def migrate_legacy_rejections():
    """기능 추가 전에는 HR이 이의를 기각하면 곧바로 '공제 제외 동의(ACCEPTED)'로 처리했다.
    마지막 응답이 HR 기각인 항목을 'HR 기각 · 다시 선택 필요'로 돌려 직원이 다시 고를 수 있게 한다."""
    from .models import Finding

    changed = 0
    for f in Finding.query.filter_by(status="ACCEPTED").all():
        if not f.responses or f.responses[-1].response_type != "HR_REJECT":
            continue
        tr = f.tax_return
        if tr.status == "CONFIRMED":
            continue   # 확정된 건은 건드리지 않는다
        f.status = "HR_REJECTED"
        if tr.status == "SUBMITTED":
            tr.status = "WAITING_RESPONSE"
            tr.submitted_at = None
        changed += 1
    if changed:
        db.session.commit()
        logging.getLogger(__name__).info("기각 항목 %d건을 '다시 선택 필요' 상태로 전환했습니다.", changed)


def create_app(test_config=None):
    load_dotenv()
    # Vercel 서버리스는 /tmp 만 쓰기 가능하다 (인스턴스마다 따로 있고 수시로 초기화되는 시연용 저장소).
    instance_path = os.environ.get("INSTANCE_PATH") or ("/tmp/instance" if os.environ.get("VERCEL") else None)
    # 정적 파일은 public/static 에 둔다: Vercel에서는 파이썬을 거치지 않고 CDN이 바로 내려준다.
    static_folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "public", "static")
    app = Flask(__name__, instance_relative_config=True, instance_path=instance_path, static_folder=static_folder)
    app.config.from_object(Config)
    os.makedirs(app.instance_path, exist_ok=True)
    app.config["SQLALCHEMY_DATABASE_URI"] = _database_url(app)
    app.config["UPLOAD_DIR"] = os.path.join(app.instance_path, "uploads")
    if test_config:
        app.config.update(test_config)
    if app.config["SQLALCHEMY_DATABASE_URI"].startswith("postgresql"):
        # Supabase 트랜잭션 풀러(6543)는 prepared statement를 지원하지 않는다.
        # 연결은 작은 풀로 재사용한다: 요청마다 새로 접속(TLS·인증)하면 그것만으로 수백 ms가 든다.
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
            "pool_size": 2, "max_overflow": 3, "pool_pre_ping": True, "pool_recycle": 240,
            "connect_args": {"prepare_threshold": None},
        }
    load_keys(app)
    os.makedirs(app.config["UPLOAD_DIR"], exist_ok=True)

    logging.basicConfig(level=logging.INFO)
    install_log_filter()

    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "로그인이 필요합니다."
    login_manager.session_protection = "strong"

    from .models import User

    @login_manager.user_loader
    def load_user(user_id):
        user = db.session.get(User, int(user_id))
        return user if user and user.active else None

    from .admin.routes import bp as admin_bp
    from .auth.routes import bp as auth_bp
    from .employee.routes import bp as employee_bp
    from .hr.routes import bp as hr_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(employee_bp)
    app.register_blueprint(hr_bp)
    app.register_blueprint(admin_bp)

    @app.route("/")
    def index():
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        if current_user.has_role("HR") and not current_user.has_role("EMPLOYEE"):
            return redirect(url_for("hr.dashboard"))
        if current_user.has_role("ADMIN") and not current_user.has_role("EMPLOYEE", "HR"):
            return redirect(url_for("admin.years"))
        return redirect(url_for("employee.home"))

    @app.before_request
    def force_password_change():
        if (current_user.is_authenticated and current_user.must_change_pw
                and not app.config["PASSWORDLESS_LOGIN"]
                and request.endpoint not in ("auth.change_password", "auth.logout", "static")):
            return redirect(url_for("auth.change_password"))

    @app.after_request
    def security_headers(resp):
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "frame-ancestors 'none'; form-action 'self'; base-uri 'self'"
        )
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        if current_user.is_authenticated:
            resp.headers["Cache-Control"] = "no-store"
        return resp

    # 가져온(import) 매크로에서도 쓸 수 있도록 전역으로 등록
    app.jinja_env.globals.update(C=constants, won=constants.won)

    @app.template_filter("dt")
    def fmt_dt(value):
        return value.strftime("%Y-%m-%d %H:%M") if value else "-"

    for code, msg in ((403, "접근 권한이 없습니다."), (404, "페이지를 찾을 수 없습니다."),
                      (413, "파일이 너무 큽니다."), (400, "잘못된 요청입니다. 페이지를 새로고침한 뒤 다시 시도해 주세요.")):
        app.register_error_handler(code, lambda e, c=code, m=msg: (render_template("error.html", code=c, message=m), c))

    register_cli(app)
    with app.app_context():
        init_db()
        if os.environ.get("DEMO_AUTO_SEED", "").strip() in ("1", "true", "True", "yes"):
            from .seeds import seed_all
            try:
                seed_all(demo=True)   # 이미 있으면 건너뛰므로 여러 번 불러도 된다
            except Exception:         # 다른 인스턴스가 동시에 시드한 경우(중복 키) — 이미 들어가 있으면 그만이다
                db.session.rollback()
                logging.getLogger(__name__).warning("데모 시드 건너뜀", exc_info=True)
    return app


def register_cli(app):
    @app.cli.command("seed")
    @click.option("--demo", is_flag=True, help="데모 사용자도 함께 생성")
    def seed_cmd(demo):
        """2026년 귀속 규칙(예시)과 관리자 계정을 생성한다."""
        from .seeds import seed_all
        seed_all(demo=demo)
        click.echo("시드 데이터 생성 완료")

    @app.cli.command("purge-files")
    def purge_cmd():
        """보관 기간이 지난 증빙 파일을 폐기한다."""
        from .services.files import purge_expired
        n = purge_expired()
        click.echo(f"폐기한 파일: {n}건")
