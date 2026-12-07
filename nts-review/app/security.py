import hashlib
import hmac
import logging
import re
from functools import wraps

from cryptography.fernet import Fernet
from flask import abort, current_app, request
from flask_login import current_user, login_required

# 주민등록번호/외국인등록번호 (뒷자리가 일부 마스킹된 형태 포함)
RRN_RE = re.compile(r"(?<!\d)(\d{6})\s*-?\s*([1-8])(\d{6})(?!\d)")


def mask_rrn(text):
    if not text:
        return text
    return RRN_RE.sub(lambda m: f"{m.group(1)}-{m.group(2)}******", str(text))


class RRNMaskFilter(logging.Filter):
    """로그에 주민등록번호가 남지 않도록 마스킹한다 (PRD F-PRIV-03)."""

    def filter(self, record):
        try:
            msg = record.getMessage()
        except Exception:
            return True
        masked = mask_rrn(msg)
        if masked != msg:
            record.msg = masked
            record.args = ()
        return True


def install_log_filter():
    flt = RRNMaskFilter()
    for name in ("", "werkzeug", "flask.app", "waitress"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, RRNMaskFilter) for f in logger.filters):
            logger.addFilter(flt)
        for handler in logger.handlers:
            if not any(isinstance(f, RRNMaskFilter) for f in handler.filters):
                handler.addFilter(flt)


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not current_user.has_role(*roles):
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def identity_hash(name, birth_date):
    if not name or not birth_date:
        return None
    key = current_app.config["HMAC_KEY"].encode()
    msg = f"{name.strip()}|{birth_date.isoformat()}".encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def fernet():
    return Fernet(current_app.config["FILE_ENC_KEY"].encode())


def client_ip():
    return request.remote_addr if request else None


PASSWORD_HELP = "10자 이상, 영문 대문자·소문자·숫자·특수문자 중 3종류 이상"


def password_ok(pw):
    if not pw or len(pw) < 10:
        return False
    kinds = sum([
        bool(re.search(r"[a-z]", pw)),
        bool(re.search(r"[A-Z]", pw)),
        bool(re.search(r"\d", pw)),
        bool(re.search(r"[^A-Za-z0-9]", pw)),
    ])
    return kinds >= 3
