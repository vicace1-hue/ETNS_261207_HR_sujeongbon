"""주택자금 공제(주택임차차입금 원리금상환액·장기주택저당차입금 이자상환액·주택마련저축·월세)가
중복 반영되지 않는지 확인하는 테스트.

중복이 생길 수 있는 경로:
1) 파서: 항목 제목 오인식, 상세 줄의 소계를 합계로 한 번 더 더함
2) 업로드: 재업로드, 같은 파일을 한 번에 두 번 선택
3) 직접 추가: 간소화 자료에 이미 있는 항목을 또 입력
4) 판정·세액 추정: 같은 항목이 두 번 판정되거나 합계에 두 번 들어감
"""
import io
from collections import Counter

from make_sample_pdf import SAMPLE, build_pdf

from app.models import DeductionItem, Finding
from app.parsers.y2026 import parse_lines
from app.services.estimate import estimate_for_return

from .test_flow import family_form, get_tr, start, upload

HONG = ("홍길동", "850315-1234567")
SPOUSE = ("김영희", "870720-2234567")

HOUSING = [
    ("주택임차차입금 원리금상환액", [(*HONG, ["대출기관 가상은행  상환액 1,800,000"], 1_800_000)]),
    ("장기주택저당차입금 이자상환액", [(*HONG, ["취급기관 가상은행  이자상환액 5,000,000"], 5_000_000)]),
    ("주택마련저축", [(*HONG, ["주택청약종합저축  납입액 2,400,000"], 2_400_000)]),
    ("월세액", [(*HONG, ["임대인 가상인  월세 7,200,000"], 7_200_000),
               (*SPOUSE, ["임대인 가상인  월세 6,000,000"], 6_000_000)]),
]
EXPECTED_SELF = {"HOUSING_RENT_LOAN": 1_800_000, "HOUSING_MORTGAGE": 5_000_000,
                 "HOUSING_SAVING": 2_400_000, "HOUSING_RENT": 7_200_000}


def _lines(sections):
    out = ["2026년 귀속 소득·세액공제증명서류 : 기본내역 [인적사항]", f"근로자 성명 {HONG[0]}  주민등록번호 {HONG[1]}"]
    for title, people in sections:
        out.append(f"2026년 귀속 소득·세액공제증명서류 : 기본내역 [{title}]")
        for name, rrn, details, total in people:
            out.append(f"성명 {name}  주민등록번호 {rrn}")
            out.extend(details)
            out.append(f"인별합계금액 {total:,}")
    return out


def _housing_by_person(res):
    got = {}
    for it in res.merged_items():
        if it.category == "HOUSING":
            got.setdefault(it.person_key[0], {})[it.sub_type] = it.amount
    return got


# ---------------------------------------------------------------- 1) 파서

def test_parser_maps_each_housing_heading_to_its_own_sub_type_once():
    res = parse_lines(_lines(HOUSING))
    got = _housing_by_person(res)
    assert got["홍길동"] == EXPECTED_SELF
    assert got["김영희"] == {"HOUSING_RENT": 6_000_000}
    # 같은 사람·세부유형이 두 번 나오지 않는다
    keys = Counter((it.person_key, it.sub_type) for it in res.merged_items())
    assert max(keys.values()) == 1


def test_parser_does_not_add_lender_subtotals_on_top_of_person_total():
    """대출기관별 '합계금액' 줄 다음에 '인별합계금액'이 오면 인별합계만 반영한다."""
    lines = _lines([("주택임차차입금 원리금상환액", [(*HONG, [
        "대출기관 가상은행  합계금액 1,000,000",
        "대출기관 가상저축은행  합계금액 800,000",
    ], 1_800_000)])])
    got = _housing_by_person(parse_lines(lines))
    assert got["홍길동"] == {"HOUSING_RENT_LOAN": 1_800_000}


def test_parser_keeps_lender_subtotals_when_no_person_total():
    """인별합계 줄이 없는 양식이면 기관별 합계를 더한 값이 반영된다(빠뜨리지 않음)."""
    lines = ["2026년 귀속 소득·세액공제증명서류 : 기본내역 [인적사항]", f"근로자 성명 {HONG[0]}  주민등록번호 {HONG[1]}",
             "2026년 귀속 소득·세액공제증명서류 : 기본내역 [주택임차차입금 원리금상환액]",
             f"성명 {HONG[0]}  주민등록번호 {HONG[1]}",
             "대출기관 가상은행  합계금액 1,000,000",
             "대출기관 가상저축은행  합계금액 800,000"]
    got = _housing_by_person(parse_lines(lines))
    assert got["홍길동"] == {"HOUSING_RENT_LOAN": 1_800_000}


def test_same_heading_on_two_pages_is_summed_not_duplicated():
    """같은 항목이 두 쪽에 나뉘어 나오면(서로 다른 상환분) 합산하되 항목은 하나로 저장된다."""
    lines = _lines([("월세액", [(*HONG, ["1~6월"], 3_600_000)]),
                    ("월세액", [(*HONG, ["7~12월"], 3_600_000)])])
    res = parse_lines(lines)
    rent = [it for it in res.merged_items() if it.sub_type == "HOUSING_RENT"]
    assert len(rent) == 1 and rent[0].amount == 7_200_000


# ---------------------------------------------------------------- 2) 업로드

def _housing_items(app):
    tr = get_tr(app)
    return [(i.dependent.name, i.sub_type, i.amount, i.source) for i in tr.items if i.category == "HOUSING"]


def test_reupload_replaces_housing_items(app, client):
    start(client)
    pdf = build_pdf(sample=SAMPLE + HOUSING)
    upload(client, pdf)
    with app.app_context():
        first = sorted(_housing_items(app))
    upload(client, pdf)
    with app.app_context():
        assert sorted(_housing_items(app)) == first
        assert len(first) == 5
        assert sum(a for n, _, a, _ in first if n == "홍길동") == sum(EXPECTED_SELF.values())


def test_same_file_selected_twice_counts_once(app, client):
    start(client)
    pdf = build_pdf(sample=SAMPLE + HOUSING)
    r = client.post("/me/upload", data={"pdfs": [(io.BytesIO(pdf), "a.pdf"), (io.BytesIO(pdf), "a_copy.pdf")]},
                    content_type="multipart/form-data", follow_redirects=True)
    assert "같은 파일" in r.get_data(as_text=True)
    with app.app_context():
        items = _housing_items(app)
        self_amounts = {s: a for n, s, a, _ in items if n == "홍길동"}
        assert self_amounts == EXPECTED_SELF


# ---------------------------------------------------------------- 3) 직접 추가 · 4) 판정/세액 추정

def _setup(app, client):
    start(client)
    upload(client, build_pdf(sample=SAMPLE + HOUSING))
    with app.app_context():
        form = family_form(get_tr(app))
    client.post("/me/family", data=form)


def test_each_housing_item_judged_once_and_estimate_counts_once(app, client):
    _setup(app, client)
    with app.app_context():
        tr = get_tr(app)
        findings = tr.active_findings()
        fkeys = Counter(f.fkey for f in findings)
        assert max(fkeys.values()) == 1
        housing_items = [i for i in tr.items if i.category == "HOUSING"]
        for it in housing_items:
            own = [f for f in findings if f.item_key == it.key]
            assert len(own) == 1, (it.dependent.name, it.sub_type, [f.rule_code for f in own])
        # 배우자 월세는 본인 명의가 아니어서 공제 불가 1건, 세액 추정 합계에도 1번만
        spouse_rent = next(f for f in findings if f.category == "HOUSING" and f.effective_result == "FAIL")
        assert spouse_rent.rule_code == "R-HOU-01" and spouse_rent.impact_amount == 6_000_000
        est = estimate_for_return(tr, [f for f in findings if f.effective_result == "FAIL"])
        assert spouse_rent.id in est["by_id"]
        assert sum(1 for fid in est["by_id"] if fid == spouse_rent.id) == 1


def test_manual_housing_item_already_in_pdf_is_flagged(app, client):
    _setup(app, client)
    with app.app_context():
        tr = get_tr(app)
        self_dep = next(d for d in tr.dependents if d.relation == "SELF")
    client.post("/me/items", data={"dependent_id": self_dep.id, "sub_type": "HOUSING_RENT", "amount": "7200000"})
    with app.app_context():
        tr = get_tr(app)
        manual = next(i for i in tr.items if i.source == "MANUAL")
        dup = [f for f in tr.active_findings() if f.item_key == manual.key and f.rule_code == "R-ITEM-DUP"]
        assert len(dup) == 1 and dup[0].result == "REVIEW" and dup[0].needs_response
        assert "중복" in dup[0].reason
        # 중복 의심 항목은 '공제 가능'으로 함께 표시하지 않는다
        assert not [f for f in tr.active_findings() if f.item_key == manual.key and f.result == "PASS"]

    # 직접 추가 항목을 지우면 경고도 사라진다
    client.post(f"/me/items/{manual.id}/delete")
    with app.app_context():
        tr = get_tr(app)
        assert not [f for f in tr.active_findings() if f.rule_code == "R-ITEM-DUP"]


def test_manual_housing_item_not_in_pdf_is_not_flagged(app, client):
    _setup(app, client)
    with app.app_context():
        tr = get_tr(app)
        self_dep = next(d for d in tr.dependents if d.relation == "SELF")
    # 간소화 자료에 없는 사람 명의 항목(배우자 주택마련저축)은 중복 아님
    with app.app_context():
        spouse = next(d for d in get_tr(app).dependents if d.name == "김영희")
    client.post("/me/items", data={"dependent_id": spouse.id, "sub_type": "HOUSING_SAVING", "amount": "1000000"})
    with app.app_context():
        assert not [f for f in get_tr(app).active_findings() if f.rule_code == "R-ITEM-DUP"]
    assert self_dep  # noqa


def test_ownership_question_resolves_rent_loan_vs_mortgage(app, client):
    """부양가족 화면에서 주택 보유 현황을 고르면 임차차입금·저당차입금 중 하나만 공제 가능으로 남는다."""
    _setup(app, client)
    with app.app_context():
        assert "q_home_owned_yearend" in client.get("/me/family").get_data(as_text=True)
        base = family_form(get_tr(app))

    def granted():
        tr = get_tr(app)
        out = set()
        for it in tr.items:
            if it.sub_type in ("HOUSING_RENT_LOAN", "HOUSING_MORTGAGE"):
                fs = [f for f in tr.active_findings() if f.item_key == it.key]
                if [f.result for f in fs] == ["PASS"]:
                    out.add(it.sub_type)
        return out

    with app.app_context():
        assert granted() == set()                    # 미선택: 둘 다 '확인 필요'
    for status, expected in (("NONE", {"HOUSING_RENT_LOAN"}), ("ONE", {"HOUSING_MORTGAGE"}), ("MULTI", set())):
        client.post("/me/family", data={**base, "q_home_owned_yearend": status})
        with app.app_context():
            assert granted() == expected, status
