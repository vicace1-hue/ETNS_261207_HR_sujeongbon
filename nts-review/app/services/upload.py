"""간소화 PDF 업로드 처리. 원본 PDF 와 비밀번호는 저장하지 않는다."""
import hashlib

from ..extensions import db
from ..models import DeductionItem, Dependent, ParseJob
from ..parsers import ParseError, get_parser
from ..security import identity_hash
from .files import FileRejected, validate_upload


class UploadOutcome:
    def __init__(self):
        self.ok_files = 0
        self.errors = []      # [(파일명, 메시지)]
        self.warnings = []
        self.item_count = 0
        self.page_count = 0


def ingest(tr, files, password, cfg):
    """files: [(filename, bytes)]. 성공한 파일의 항목으로 NTS_PDF 항목 전체를 교체한다."""
    out = UploadOutcome()
    parser = get_parser(tr.tax_year)
    results = []
    seen = set()   # 같은 파일을 두 번 선택하면 금액이 두 배로 합산되므로 한 번만 반영 (해시는 메모리에서만 사용)
    for filename, data in files:
        digest = hashlib.sha256(data).digest()
        if digest in seen:
            out.warnings.append(f"{filename}: 같은 파일이 이미 선택되어 한 번만 반영했습니다.")
            continue
        seen.add(digest)
        try:
            validate_upload(filename, data, cfg["PDF_MAX_BYTES"], {"pdf"})
            res = parser.parse(data, password)
        except (FileRejected, ParseError) as exc:
            out.errors.append((filename, getattr(exc, "message", str(exc))))
            continue
        finally:
            data = None  # noqa: F841  원본 바이트 참조 해제
        if res.tax_year and res.tax_year != tr.tax_year:
            out.errors.append((filename, f"{res.tax_year}년 귀속 자료입니다. {tr.tax_year}년 귀속 자료를 올려 주세요."))
            continue
        if res.tax_year is None:
            out.warnings.append(f"{filename}: 귀속연도를 확인하지 못했습니다.")
        results.append(res)
        out.page_count += res.page_count
        out.warnings.extend(f"{filename}: {w}" for w in res.warnings)
        out.ok_files += 1

    tr.parse_version += 1
    version = tr.parse_version
    if results:
        _apply(tr, results, version)
        out.item_count = sum(len(r.merged_items()) for r in results)
        if out.item_count == 0:
            out.warnings.append("공제 항목을 하나도 찾지 못했습니다. 양식이 다를 수 있으니 HR 담당자가 확인합니다.")

    status = "OK" if results and not out.errors and out.item_count else ("PARTIAL" if results else "FAILED")
    db.session.add(ParseJob(
        tax_return_id=tr.id, version=version, status=status, file_count=len(files), page_count=out.page_count,
        item_count=out.item_count,
        error_code=None if status == "OK" else ("NO_ITEMS" if results and not out.item_count else "FILE_ERROR"),
        error_message="; ".join(m for _, m in out.errors)[:500] or None,
    ))
    return out


def _apply(tr, results, version):
    by_hash = {d.identity_hash: d for d in tr.dependents if d.identity_hash}
    worker = next((r.worker for r in results if r.worker), None)
    tr.name_mismatch = bool(worker and worker.name != tr.user.name)

    def dep_for(person):
        h = identity_hash(person.name, person.birth_date)
        d = by_hash.get(h)
        if d is None:
            is_self = worker is not None and person.key == worker.key
            d = Dependent(tax_return=tr, name=person.name, birth_date=person.birth_date,
                          is_foreigner=person.is_foreigner, identity_hash=h, from_pdf=True,
                          relation="SELF" if is_self else "UNKNOWN", claim_basic=is_self)
            db.session.add(d)
            by_hash[h] = d
        return d

    for item in [i for i in tr.items if i.source == "NTS_PDF"]:
        db.session.delete(item)
    db.session.flush()

    acc = {}
    for res in results:
        for p in res.persons.values():
            dep_for(p)
        for it in res.merged_items():
            person = res.persons[it.person_key]
            d = dep_for(person)
            k = (id(d), it.category, it.sub_type)
            if k in acc:
                acc[k].amount += it.amount
            else:
                acc[k] = DeductionItem(tax_return=tr, dependent=d, category=it.category, sub_type=it.sub_type,
                                       amount=it.amount, source="NTS_PDF", parse_version=version)
                db.session.add(acc[k])
    tr.evaluated_at = None
    db.session.flush()
