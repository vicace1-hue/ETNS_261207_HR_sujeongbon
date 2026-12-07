# 국세청 간소화 자료 자동 검토 시스템

`../PRD_연말정산_간소화자료_자동검토시스템.md`의 P0 범위를 구현한 Flask + SQLite 애플리케이션입니다.

## 실행

```powershell
cd "C:\Users\ETNERS\Desktop\HR 개선사항\nts-review"
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m flask --app run seed --demo      # 2026년 규칙(예시) + 데모 계정
.venv\Scripts\python run.py --port 5050                   # http://127.0.0.1:5050
```

- **테스트 모드(기본값)**: 로그인 화면에 비밀번호 입력란이 없고 사번만으로 로그인합니다. 운영 전에는 `.env`에 `PASSWORDLESS_LOGIN=0`을 넣어 비밀번호 로그인(잠금·비밀번호 변경 포함)을 다시 켜세요.
- 데모 계정과 비밀번호: `seeds/demo_users.json` (관리자 / HR / 직원 5명). 운영에서는 `--demo` 없이 시드하고 관리자 화면에서 사용자를 등록하세요.
- 시연용 가상 간소화 PDF: `samples/sample_2026_hong.pdf` (`python tools/make_sample_pdf.py`로 다시 만들 수 있고, `--password`로 비밀번호를 걸 수 있습니다). 홍길동(E1001) 계정으로 올리면 됩니다.
- 기능별 테스트 PDF와 계정 안내: [`samples/README.md`](samples/README.md) (주택자금, 맞벌이 부부, 비밀번호 PDF, 다른 연도 자료). `python tools/make_test_pdfs.py`로 다시 만들 수 있습니다.
- 운영 실행: `.venv\Scripts\python run.py --prod --port 5000` (waitress). HTTPS 뒤에 두고 `.env`에 `SESSION_COOKIE_SECURE=1`과 키 값을 설정하세요 (`.env.example` 참고).
- 증빙 파일 폐기(보관 기간 경과분): `.venv\Scripts\python -m flask --app run purge-files`. 작업 스케줄러에 하루 1회 등록을 권장합니다.
- 테스트: `.venv\Scripts\python -m pytest tests -q`

## 구조

| 경로 | 내용 |
|---|---|
| `app/parsers/` | 간소화 PDF 파서 (귀속연도별 모듈, 주민번호는 생년월일로만 변환) |
| `app/engine/evaluator.py` | 판정 엔진 (순수 함수, DB 규칙 기반) |
| `app/seed_rules.py` | 2026년 귀속 규칙 시드 — **예시 값, 운영 전 확정 필요** |
| `app/services/` | 업로드 처리, 판정 결과 동기화, 증빙 암호화 저장, 알림 |
| `app/employee`, `app/hr`, `app/admin`, `app/auth` | 화면별 블루프린트 |
| `instance/` | `app.db`, 암호화된 증빙 `uploads/`, 개발용 `keys.json` (git 제외) |

## 민감정보 처리

- 원본 PDF와 PDF 비밀번호는 메모리에서만 쓰고 저장하지 않습니다.
- DB에 주민등록번호, 진료 내역, 병원·기부처 이름, 카드번호를 담을 컬럼이 없습니다.
- 증빙 파일은 UUID 이름 + Fernet 암호화로 웹 루트 밖에 저장하고, 장애인 증빙은 HR이 승인하면 즉시 삭제합니다.
- 로그 마스킹 필터를 적용하고, PDF 라이브러리의 DEBUG 로그를 막아 두었습니다. 감사 로그는 SQLite 트리거로 수정·삭제를 막습니다.

## 운영 전 확인할 일

1. **실제 홈택스 간소화 PDF로 파서 점검**: 샘플 PDF는 양식을 흉내 낸 것입니다. 실제 PDF가 1월 중순에 열리면 `app/parsers/y2026.py`의 제목·합계 키워드를 맞춰야 할 수 있습니다.
2. **규칙 값 확정**: 관리자 > 귀속연도·규칙에서 자녀세액공제 금액, 나이·소득 기준을 세무 담당자와 확정한 뒤 잠그세요.
3. PRD 13절의 미결 사항(보관 기간, 사내 중복공제 탐지 고지, SMTP, 서버)을 정하세요.
