import os
import sys

import pytest
from cryptography.fernet import Fernet

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.seeds import create_user, seed_rules  # noqa: E402

PW = "Test!pass2026"


@pytest.fixture
def app(tmp_path, request):
    passwordless = request.node.get_closest_marker("passwordless") is not None
    app = create_app({
        "TESTING": True,
        "PASSWORDLESS_LOGIN": passwordless,
        "WTF_CSRF_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///" + str(tmp_path / "test.db"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
        "SECRET_KEY": "test-secret",
        "FILE_ENC_KEY": Fernet.generate_key().decode(),
        "HMAC_KEY": "test-hmac",
    })
    os.makedirs(app.config["UPLOAD_DIR"], exist_ok=True)
    with app.app_context():
        seed_rules(2026)
        create_user("hr01", "박인사", PW, ["HR", "EMPLOYEE"], must_change=False)
        create_user("E1001", "홍길동", PW, ["EMPLOYEE"], must_change=False)
        create_user("E1002", "김영희", PW, ["EMPLOYEE"], must_change=False)
        create_user("admin", "관리자", PW, ["ADMIN"], must_change=False)
    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def client(app):
    return app.test_client()


def login(client, emp_no, pw=PW):
    return client.post("/login", data={"emp_no": emp_no, "password": pw})


def logout(client):
    return client.post("/logout")
