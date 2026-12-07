import json

from flask_login import current_user

from .extensions import db
from .models import AuditLog
from .security import client_ip, mask_rrn


def log_action(action, target_type=None, target_id=None, result="OK", user_id=None, **detail):
    """감사 로그를 세션에 추가한다. 호출한 쪽에서 commit 한다. detail 에 민감정보를 넣지 않는다."""
    if user_id is None and current_user and getattr(current_user, "is_authenticated", False):
        user_id = current_user.id
    entry = AuditLog(
        user_id=user_id,
        action=action,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        ip=client_ip(),
        result=result,
        detail_json=mask_rrn(json.dumps(detail, ensure_ascii=False, default=str)) if detail else None,
    )
    db.session.add(entry)
    return entry
