"""증빙 파일 저장: 웹 루트 밖(instance/uploads)에 UUID 이름 + Fernet 암호화로 저장한다."""
import hashlib
import os
import uuid
from datetime import date

from flask import current_app

from ..audit import log_action
from ..extensions import db
from ..models import DocFile, TaxYear, TaxReturn, DocRequest, now
from ..security import fernet

MAGIC = {
    "pdf": [b"%PDF-"],
    "png": [b"\x89PNG\r\n\x1a\n"],
    "jpg": [b"\xff\xd8\xff"],
    "jpeg": [b"\xff\xd8\xff"],
}
MIME = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}


class FileRejected(Exception):
    pass


def validate_upload(filename, data, max_bytes, allowed):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in allowed:
        raise FileRejected(f"허용되지 않는 파일 형식입니다. ({', '.join(sorted(allowed))})")
    if len(data) == 0:
        raise FileRejected("빈 파일입니다.")
    if len(data) > max_bytes:
        raise FileRejected(f"파일 크기는 {max_bytes // (1024 * 1024)}MB 이하여야 합니다.")
    if not any(data.startswith(m) for m in MAGIC.get(ext, [])):
        raise FileRejected("파일 내용이 확장자와 일치하지 않습니다.")
    return ext


def _path(stored_name):
    return os.path.join(current_app.config["UPLOAD_DIR"], stored_name)


def store(doc_request, ext, data):
    stored = uuid.uuid4().hex
    with open(_path(stored), "wb") as fh:
        fh.write(fernet().encrypt(data))
    f = DocFile(doc_request_id=doc_request.id, stored_name=stored, original_ext=ext, size=len(data),
                sha256=hashlib.sha256(data).hexdigest())
    db.session.add(f)
    return f


def read(doc_file):
    with open(_path(doc_file.stored_name), "rb") as fh:
        return fernet().decrypt(fh.read())


def destroy(doc_file, reason):
    try:
        os.remove(_path(doc_file.stored_name))
    except FileNotFoundError:
        pass
    doc_file.deleted_at = now()
    doc_file.delete_reason = reason
    log_action("FILE_DELETE", "doc_file", doc_file.id, reason=reason)


def purge_expired(today=None):
    today = today or date.today()
    n = 0
    years = TaxYear.query.filter(TaxYear.file_retention_until.isnot(None),
                                 TaxYear.file_retention_until < today).all()
    for ty in years:
        files = (DocFile.query.join(DocRequest).join(TaxReturn)
                 .filter(TaxReturn.tax_year == ty.year, DocFile.deleted_at.is_(None)).all())
        for f in files:
            destroy(f, "보관 기간 만료")
            n += 1
    db.session.commit()
    return n
