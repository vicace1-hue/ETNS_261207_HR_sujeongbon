"""알림: 화면 알림을 남기고, SMTP 가 설정되어 있으면 메일도 보낸다.
메일 본문에는 공제 내역·부양가족 정보를 넣지 않는다 (PRD F-NOTICE-05)."""
import logging
import smtplib
from email.message import EmailMessage

from flask import current_app

from ..extensions import db
from ..models import Notification

log = logging.getLogger(__name__)

MAIL_BODY = ("연말정산 자동 검토 시스템에 확인할 내용이 있습니다.\n"
             "개인 공제 내역은 보안을 위해 메일에 담지 않습니다. 시스템에 로그인해 확인해 주세요.\n\n{url}\n")


def notify(user, message, link=None, send_mail=True):
    db.session.add(Notification(user_id=user.id, message=message[:300], link=link))
    if send_mail and user.email and current_app.config.get("SMTP_HOST"):
        try:
            msg = EmailMessage()
            msg["Subject"] = "[연말정산] 확인 요청"
            msg["From"] = current_app.config["SMTP_FROM"]
            msg["To"] = user.email
            msg.set_content(MAIL_BODY.format(url=current_app.config["APP_BASE_URL"]))
            with smtplib.SMTP(current_app.config["SMTP_HOST"], current_app.config["SMTP_PORT"], timeout=10) as s:
                s.send_message(msg)
        except Exception as exc:  # 메일 실패가 업무를 막지 않도록
            log.warning("메일 발송 실패: %s", type(exc).__name__)
