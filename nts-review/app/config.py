import json
import os
import secrets
from datetime import timedelta
from pathlib import Path

from cryptography.fernet import Fernet


def _env_bool(name, default=False):
    return os.environ.get(name, "1" if default else "0").strip() in ("1", "true", "True", "yes")


class Config:
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    MAX_CONTENT_LENGTH = 25 * 1024 * 1024          # 요청 전체 상한
    PDF_MAX_BYTES = 20 * 1024 * 1024               # 간소화 PDF 1건
    DOC_MAX_BYTES = 10 * 1024 * 1024               # 추가 증빙 1건
    DOC_ALLOWED_EXT = {"pdf", "jpg", "jpeg", "png"}
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=30)
    SESSION_REFRESH_EACH_REQUEST = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE")
    REMEMBER_COOKIE_DURATION = timedelta(seconds=0)
    # 테스트 버전: 사번만으로 로그인 (비밀번호 입력란 없음). 운영 전 반드시 PASSWORDLESS_LOGIN=0 으로 끄세요.
    PASSWORDLESS_LOGIN = _env_bool("PASSWORDLESS_LOGIN", default=True)
    LOGIN_MAX_FAILURES = 5
    LOGIN_LOCK_MINUTES = 15
    SMTP_HOST = os.environ.get("SMTP_HOST", "")
    SMTP_PORT = int(os.environ.get("SMTP_PORT", "25") or 25)
    SMTP_FROM = os.environ.get("SMTP_FROM", "")
    APP_BASE_URL = os.environ.get("APP_BASE_URL", "http://127.0.0.1:5000")


def load_keys(app):
    """SECRET_KEY / 파일 암호화 키 / HMAC 키를 환경변수에서 읽고, 없으면 개발용으로 instance/keys.json 에 생성한다."""
    key_file = Path(app.instance_path) / "keys.json"
    stored = {}
    if key_file.exists():
        stored = json.loads(key_file.read_text(encoding="utf-8"))
    changed = False
    defaults = {
        "SECRET_KEY": lambda: secrets.token_hex(32),
        "FILE_ENC_KEY": lambda: Fernet.generate_key().decode(),
        "HMAC_KEY": lambda: secrets.token_hex(32),
    }
    for name, gen in defaults.items():
        value = os.environ.get(name) or app.config.get(name) or stored.get(name)
        if not value:
            value = gen()
            stored[name] = value
            changed = True
        app.config[name] = value
    if changed:
        key_file.write_text(json.dumps(stored), encoding="utf-8")
