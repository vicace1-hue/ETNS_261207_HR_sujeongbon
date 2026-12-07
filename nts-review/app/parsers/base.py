"""간소화 자료 PDF 파서 공통부.

민감정보 처리 원칙:
- PDF 바이트는 메모리에서만 다루고 디스크에 쓰지 않는다.
- 주민등록번호는 읽는 즉시 생년월일·내외국인 구분으로 바꾸고 원문은 결과에 담지 않는다.
- 지출처명(병원·학교·기부처), 진료 내역, 카드번호는 추출하지 않는다. 합계 금액만 가져온다.
"""
import io
import logging
import re
from dataclasses import dataclass, field
from datetime import date

import pdfplumber
import pikepdf

# pdfminer 의 DEBUG 로그는 PDF 내부 내용을 그대로 찍으므로 막는다 (민감정보 로그 유출 방지)
for _name in ("pdfminer", "pdfplumber", "pikepdf"):
    logging.getLogger(_name).setLevel(logging.WARNING)


class ParseError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Person:
    name: str
    birth_date: date | None
    is_foreigner: bool

    @property
    def key(self):
        return (self.name, self.birth_date)


@dataclass
class ParsedItem:
    person_key: tuple
    category: str
    sub_type: str
    amount: int


@dataclass
class ParseResult:
    tax_year: int | None = None
    worker: Person | None = None
    persons: dict = field(default_factory=dict)
    items: list = field(default_factory=list)
    page_count: int = 0
    warnings: list = field(default_factory=list)

    def merged_items(self):
        """(사람, 세부유형)별 합계."""
        acc = {}
        for it in self.items:
            k = (it.person_key, it.category, it.sub_type)
            acc[k] = acc.get(k, 0) + it.amount
        return [ParsedItem(k[0], k[1], k[2], v) for k, v in acc.items()]


PDF_MAGIC = b"%PDF-"

# 주민번호: 앞 6자리 + 성별 1자리 + 뒤 6자리(숫자 또는 마스킹)
RRN_RE = re.compile(r"(?<!\d)(\d{2})(\d{2})(\d{2})\s*-\s*([1-8])(?:\d{6}|\*{6}|\d\*{5}|\*+)(?!\d)")
NAME_LABELS = {
    "성명", "주민등록번호", "근로자", "소득자", "수익자", "계약자", "피보험자", "학생", "대상자",
    "의료비공제대상자", "공제대상자", "사용자", "기부자", "기부금", "인적사항", "주민번호",
    "외국인등록번호", "본인", "부양가족", "명의자",
}
AMOUNT_RE = re.compile(r"(인별\s*합계\s*금액|합\s*계\s*금\s*액|인별\s*합계)\s*[:：]?\s*(-?[\d,]+)")
YEAR_RE = re.compile(r"(20\d{2})\s*년\s*귀속")


def birth_from_rrn(yy, mm, dd, gender_digit):
    century = 1900 if gender_digit in "1256" else 2000
    try:
        return date(century + int(yy), int(mm), int(dd))
    except ValueError:
        return None


def find_person(line):
    """줄에서 성명 + 주민번호를 찾아 Person 으로 바꾼다. 주민번호 원문은 반환하지 않는다."""
    m = RRN_RE.search(line)
    if not m:
        return None
    tokens = re.findall(r"[가-힣]+", line[: m.start()])
    name = next((t for t in reversed(tokens) if 2 <= len(t) <= 5 and t not in NAME_LABELS), None)
    if not name:
        return None
    yy, mm, dd, g = m.groups()
    return Person(name=name, birth_date=birth_from_rrn(yy, mm, dd, g), is_foreigner=g in "5678")


def open_pdf_bytes(data: bytes, password: str | None):
    """비밀번호가 있으면 메모리에서 복호화한 뒤 pdfplumber 객체를 돌려준다."""
    if not data.startswith(PDF_MAGIC):
        raise ParseError("NOT_PDF", "PDF 파일이 아닙니다.")
    try:
        with pikepdf.open(io.BytesIO(data), password=password or "") as pdf:
            out = io.BytesIO()
            pdf.save(out)
            out.seek(0)
    except pikepdf.PasswordError:
        raise ParseError("PASSWORD", "PDF 비밀번호가 필요하거나 올바르지 않습니다.")
    except pikepdf.PdfError:
        raise ParseError("BROKEN_PDF", "PDF 파일을 열 수 없습니다.")
    return pdfplumber.open(out)


def extract_lines(data: bytes, password: str | None):
    pdf = open_pdf_bytes(data, password)
    lines = []
    try:
        for page in pdf.pages:
            txt = page.extract_text() or ""
            lines.extend(l.strip() for l in txt.splitlines() if l.strip())
        page_count = len(pdf.pages)
    finally:
        pdf.close()
    return lines, page_count
