"""2026년 귀속 간소화 자료 파서.

간소화 자료는 '항목 제목 줄 → 사람(성명·주민번호) 줄 → 상세 → 인별합계금액 줄' 구조로 되어 있다.
양식이 바뀌면 이 모듈만 고치거나 y2027.py 를 새로 만든다 (PRD F-UPLOAD-09).
실제 홈택스 PDF 로 1월 중순 양식 점검이 필요하다.
"""
from .base import AMOUNT_RE, YEAR_RE, ParsedItem, ParseResult, extract_lines, find_person

# (키워드, 분류, 기본 세부유형) — 구체적인 것부터
SECTIONS = [
    ("실손의료보험금", None, None),
    ("보장성", "INSURANCE", "INS_GENERAL"),   # 장애인전용 여부는 상세 줄에서 구분
    ("의료비", "MEDICAL", "MED_GENERAL"),
    ("교육비", "EDUCATION", "EDU_GENERAL"),
    ("직불카드", "CARD", "CARD_DEBIT"),
    ("현금영수증", "CARD", "CARD_CASH"),
    ("신용카드", "CARD", "CARD_CREDIT"),
    ("기부금", "DONATION", "DON_GENERAL"),
    ("퇴직연금", "PENSION", "PENSION_RETIRE"),
    ("연금저축", "PENSION", "PENSION_SAVING"),
    ("주택임차차입금", "HOUSING", "HOUSING_RENT_LOAN"),
    ("장기주택저당", "HOUSING", "HOUSING_MORTGAGE"),
    ("주택마련저축", "HOUSING", "HOUSING_SAVING"),
    ("월세", "HOUSING", "HOUSING_RENT"),
]

SUBTYPE_HINTS = {
    "INSURANCE": [("장애인전용", "INS_DISABLED")],
    "EDUCATION": [
        ("대학원", "EDU_GRAD"), ("특수교육", "EDU_DISABLED"), ("교복", "EDU_UNIFORM"),
        ("체험학습", "EDU_FIELD"), ("학자금", "EDU_LOAN"), ("취학전", "EDU_PRESCHOOL"),
        ("유치원", "EDU_PRESCHOOL"), ("어린이집", "EDU_PRESCHOOL"), ("대학", "EDU_UNIV"),
        ("초중고", "EDU_SCHOOL"), ("초등", "EDU_SCHOOL"), ("중학", "EDU_SCHOOL"), ("고등학교", "EDU_SCHOOL"),
    ],
    "DONATION": [
        ("정치자금", "DON_POLITICAL"), ("우리사주", "DON_ESOP"), ("특례", "DON_SPECIAL"), ("법정", "DON_SPECIAL"),
        ("종교단체외", "DON_GENERAL"), ("종교단체 외", "DON_GENERAL"), ("종교단체", "DON_RELIGIOUS"),
        ("일반기부금", "DON_GENERAL"),
    ],
    "MEDICAL": [
        ("난임", "MED_INFERTILITY"), ("미숙아", "MED_PREMATURE"), ("선천성", "MED_PREMATURE"),
        ("산후조리", "MED_POSTNATAL"), ("안경", "MED_GLASSES"), ("콘택트", "MED_GLASSES"),
    ],
}


def _is_heading(line):
    s = line.lstrip()
    return "귀속" in line or s.startswith(("[", "■", "<", "【"))


def _match_section(line):
    for kw, cat, sub in SECTIONS:
        if kw in line:
            return kw, cat, sub
    return None


def parse_lines(lines, page_count=0) -> ParseResult:
    res = ParseResult(page_count=page_count)
    section = None          # (category, default_sub)
    sub_type = None
    person = None
    first_person = None
    subtotals = []          # 현재 (항목, 사람)에서 '합계금액'(기관별 소계) 줄로 넣은 항목 — 인별합계가 오면 대체

    for line in lines:
        if res.tax_year is None:
            m = YEAR_RE.search(line)
            if m:
                res.tax_year = int(m.group(1))

        if _is_heading(line):
            hit = _match_section(line)
            if hit:
                _, cat, sub = hit
                section = (cat, sub) if cat else None
                sub_type = sub
                person = None
                subtotals = []
                continue

        p = find_person(line)
        if p:
            res.persons.setdefault(p.key, p)
            if first_person is None:
                first_person = p
            if res.worker is None and ("근로자" in line or "소득자" in line):
                res.worker = p
            person = p
            subtotals = []
            if section:
                sub_type = section[1]
            continue

        if section:
            for kw, st in SUBTYPE_HINTS.get(section[0], []):
                if kw in line:
                    sub_type = st
                    break

        m = AMOUNT_RE.search(line)
        if m and section:
            amount = int(m.group(2).replace(",", ""))
            target = person or res.worker or first_person
            if target is None:
                res.warnings.append(f"{section[0]} 합계의 대상자를 찾지 못했습니다.")
                continue
            is_person_total = m.group(1).replace(" ", "").startswith("인별")
            if is_person_total and subtotals:
                # 기관별 소계를 이미 넣었다면 인별합계로 대체한다 (중복 합산 방지)
                for it in subtotals:
                    res.items.remove(it)
                subtotals = []
            if amount > 0:
                it = ParsedItem(target.key, section[0], sub_type or section[1], amount)
                res.items.append(it)
                if not is_person_total:
                    subtotals.append(it)
            if section[0] in SUBTYPE_HINTS:
                sub_type = section[1]

    if res.worker is None:
        res.worker = first_person
    return res


def parse(data: bytes, password: str | None = None) -> ParseResult:
    lines, pages = extract_lines(data, password)
    try:
        return parse_lines(lines, pages)
    finally:
        lines.clear()   # 원문 텍스트를 즉시 버린다
