"""기능별 테스트용 가상 간소화 자료 PDF 묶음 생성기.

모든 인물·주민등록번호는 가상입니다(뒷자리 1234567 / 2234567 / 3234567 / 4234567).
각 시나리오는 seeds/demo_users.json 의 테스트 계정과 짝을 이룹니다. 자세한 사용법은 samples/README.md.

사용: python tools/make_test_pdfs.py   → samples/ 폴더에 PDF 생성
"""
import os

from make_sample_pdf import SAMPLE, WORKER, build_pdf

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "samples")
PDF_PASSWORD = "test1234"

# ---- E1003 이주택: 주택자금·월세
LEE = ("이주택", "880512-1234567")
LEE_SPOUSE = ("정은비", "900303-2234567")
HOUSING_SAMPLE = [
    ("주택임차차입금 원리금상환액", [
        # 대출기관별 소계 + 인별합계 → 1,800,000원만 반영돼야 함 (중복 합산 방지 확인)
        (*LEE, ["대출기관 가상은행  합계금액 1,000,000", "대출기관 가상저축은행  합계금액 800,000"], 1_800_000),
    ]),
    ("장기주택저당차입금 이자상환액", [(*LEE, ["취급기관 가상은행  이자상환액 5,000,000"], 5_000_000)]),
    ("주택마련저축", [(*LEE, ["주택청약종합저축  납입액 2,400,000"], 2_400_000)]),
    ("월세액", [
        (*LEE, ["임대인 가상인  월세 7,200,000"], 7_200_000),
        (*LEE_SPOUSE, ["임대인 가상인  월세 6,000,000"], 6_000_000),   # 본인 명의 아님 → 공제 불가
    ]),
    ("신용카드", [(*LEE, ["일반 사용분"], 15_000_000)]),
]

# ---- E1004 박맞벌 / E1005 최배우: 맞벌이 부부가 같은 자녀를 함께 공제 신청
PARK = ("박맞벌", "830707-1234567")
CHOI = ("최배우", "850909-2234567")
SKY = ("박하늘", "120601-3234567")    # 2026년 만 14세
SEA = ("박바다", "190315-4234567")    # 2026년 만 7세 → 자녀세액공제 나이 미달
PARK_SAMPLE = [
    ("보장성 보험", [(*PARK, ["계약자 박맞벌  보험사 가상생명"], 900_000),
                (*SKY, ["계약자 박맞벌  보험사 가상화재"], 400_000)]),
    ("교육비", [(*SKY, ["교육비구분 초중고"], 700_000)]),
    ("신용카드", [(*PARK, ["일반 사용분"], 20_000_000)]),
]
CHOI_SAMPLE = [
    ("의료비", [(*SKY, ["의료기관 가상소아과"], 1_200_000)]),
    ("신용카드", [(*CHOI, ["일반 사용분"], 12_000_000)]),
]

SCENARIOS = [
    # (파일명, 설명, build_pdf 인자)
    ("test_2026_E1003_housing.pdf", "E1003 이주택 · 주택자금/월세",
     dict(worker=LEE, sample=HOUSING_SAMPLE, extra_people=[LEE_SPOUSE])),
    ("test_2026_E1003_housing_pw.pdf", f"E1003 이주택 · 같은 자료, 비밀번호 {PDF_PASSWORD}",
     dict(worker=LEE, sample=HOUSING_SAMPLE, extra_people=[LEE_SPOUSE], password=PDF_PASSWORD)),
    ("test_2026_E1004_dual_income.pdf", "E1004 박맞벌 · 맞벌이(자녀 2명)",
     dict(worker=PARK, sample=PARK_SAMPLE, extra_people=[CHOI, SKY, SEA])),
    ("test_2026_E1005_dual_income_spouse.pdf", "E1005 최배우 · 맞벌이 배우자(같은 자녀)",
     dict(worker=CHOI, sample=CHOI_SAMPLE, extra_people=[PARK, SKY])),
    ("test_2025_E1001_wrong_year.pdf", "E1001 홍길동 · 2025년 귀속(업로드 거부 확인)",
     dict(year=2025, worker=WORKER, sample=SAMPLE)),
]


RENT_PROOF = "test_2026_E1003_rent_proof.pdf"


def build_rent_proof() -> bytes:
    """월세 증빙 제출 단계용 가상 서류(임대차계약서 사본 + 이체 내역). 실제 계약 정보 아님."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    from make_sample_pdf import _font
    font = _font()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    _, h = A4
    lines = ["[테스트용 가상 서류] 임대차계약서 사본 및 월세 이체 내역",
             "", "임차인: 이주택    임대인: 가상인", "주소: 가상시 가상구 테스트로 1",
             "월세: 600,000원 × 12개월 = 7,200,000원 (2026.01 ~ 2026.12)",
             "이체 계좌: ***-****-**** (가림 처리)", "", "※ 시스템 테스트용으로 만든 가상 문서입니다."]
    c.setFont(font, 11)
    for i, t in enumerate(lines):
        c.drawString(40, h - 60 - i * 20, t)
    c.showPage()
    c.save()
    return buf.getvalue()


def build(name):
    _, _, kwargs = next(s for s in SCENARIOS if s[0] == name)
    return build_pdf(**kwargs)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    for name, desc, kwargs in SCENARIOS:
        path = os.path.join(OUT_DIR, name)
        with open(path, "wb") as fh:
            fh.write(build_pdf(**kwargs))
        print(f"생성: {name}  ({desc})")
    with open(os.path.join(OUT_DIR, RENT_PROOF), "wb") as fh:
        fh.write(build_rent_proof())
    print(f"생성: {RENT_PROOF}  (E1003 월세 증빙 제출용 가상 서류)")


if __name__ == "__main__":
    main()
