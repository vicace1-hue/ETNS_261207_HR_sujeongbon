"""테스트·시연용 가상 간소화 자료 PDF 생성기.

실제 개인 자료가 아닌 가상 인물·가상 주민번호(뒷자리 1234567 등)를 사용한다.
레이아웃은 간소화 자료의 '항목 제목 → 대상자 → 인별합계금액' 흐름을 흉내 낸 것이며,
실제 홈택스 양식과 다를 수 있다.

사용: python tools/make_sample_pdf.py [출력경로] [--password 비밀번호]
"""
import io
import os
import sys

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

FONT_CANDIDATES = [r"C:\Windows\Fonts\malgun.ttf", "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
                   "/System/Library/Fonts/AppleSDGothicNeo.ttc"]

WORKER = ("홍길동", "850315-1234567")

# (항목 제목, [(성명, 주민번호, [상세 줄...], 합계)])
SAMPLE = [
    ("보장성 보험, 장애인전용보장성보험", [
        ("홍길동", "850315-1234567", ["계약자 홍길동  보험사 가상생명"], 1200000),
        ("이순자", "551212-2234567", ["계약자 홍길동  보험사 가상화재"], 600000),
        ("홍판서", "680101-1234567", ["계약자 홍길동  보험사 가상생명"], 800000),
    ]),
    ("의료비", [
        ("김영희", "870720-2234567", ["의료기관 가상병원  진료 내역 생략"], 2300000),
        ("이순자", "551212-2234567", ["의료기관 가상의원"], 3500000),
    ]),
    ("교육비", [
        ("홍민준", "150410-3234567", ["교육비구분 초중고"], 500000),
        ("이순자", "551212-2234567", ["교육비구분 대학교"], 2000000),
        ("홍길동", "850315-1234567", ["교육비구분 대학원"], 6000000),
    ]),
    ("신용카드", [
        ("홍길동", "850315-1234567", ["일반 사용분"], 18000000),
        ("홍미진", "960505-2234567", ["일반 사용분"], 4000000),
    ]),
    ("직불카드 등", [
        ("김영희", "870720-2234567", ["일반 사용분"], 7000000),
    ]),
    ("기부금", [
        ("홍길동", "850315-1234567", ["기부유형 일반기부금(종교단체)  기부처 가상교회"], 1200000),
        ("김영희", "870720-2234567", ["기부유형 일반기부금(종교단체외)  기부처 가상재단"], 300000),
    ]),
]

# 의료비/교육비 자료가 없는 부양가족 (인적사항만 표시)
EXTRA_PEOPLE = [("홍서연", "200825-4234567")]


def _font():
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            pdfmetrics.registerFont(TTFont("KR", path))
            return "KR"
    raise RuntimeError("한글 TTF 폰트를 찾지 못했습니다.")


def build_pdf(year=2026, worker=WORKER, sample=SAMPLE, password=None, extra_people=None) -> bytes:
    font = _font()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4

    def page_header(title):
        c.setFont(font, 13)
        c.drawString(40, height - 50, f"{year}년 귀속 소득·세액공제증명서류 : 기본내역 [{title}]")
        c.setFont(font, 10)
        return height - 80

    y = page_header("인적사항")
    c.drawString(40, y, f"근로자 성명 {worker[0]}  주민등록번호 {worker[1]}")
    y -= 18
    for name, rrn in (EXTRA_PEOPLE if extra_people is None else extra_people):
        c.drawString(40, y, f"부양가족 성명 {name}  주민등록번호 {rrn}")
        y -= 18
    c.showPage()

    for title, people in sample:
        y = page_header(title)
        for name, rrn, details, total in people:
            c.drawString(40, y, f"성명 {name}  주민등록번호 {rrn}")
            y -= 16
            for d in details:
                c.drawString(60, y, d)
                y -= 16
            c.drawString(60, y, f"인별합계금액 {total:,}")
            y -= 26
        c.showPage()
    c.save()
    data = buf.getvalue()
    if password:
        import pikepdf
        out = io.BytesIO()
        with pikepdf.open(io.BytesIO(data)) as pdf:
            pdf.save(out, encryption=pikepdf.Encryption(owner=password, user=password))
        data = out.getvalue()
    return data


if __name__ == "__main__":
    args = [a for a in sys.argv[1:]]
    pw = None
    if "--password" in args:
        i = args.index("--password")
        pw = args[i + 1]
        del args[i:i + 2]
    path = args[0] if args else os.path.join(os.path.dirname(__file__), "..", "samples", "sample_2026_hong.pdf")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(build_pdf(password=pw))
    print(f"생성: {os.path.abspath(path)}")
