"""화면 표시용 코드·라벨 모음."""

ROLES = {"EMPLOYEE": "직원", "HR": "HR 담당자", "ADMIN": "관리자"}

RELATIONS = {
    "SELF": "본인",
    "SPOUSE": "배우자",
    "LINEAL_ASCENDANT": "직계존속(부모·조부모)",
    "LINEAL_DESCENDANT": "직계비속(자녀·손자녀)",
    "SIBLING": "형제자매",
    "FOSTER": "위탁아동",
    "OTHER": "기타(수급자 등)",
    "UNKNOWN": "관계 미지정",
}

# 부양가족 소득 구간: 정확한 금액은 받지 않는다 (PRD F-FAMILY-02)
INCOME_BANDS = {
    "NONE": "소득 없음",
    "WAGE_UNDER": "근로소득만 있고 총급여 {wage_only_limit} 이하",
    "UNDER": "연간 소득금액 {income_limit} 이하",
    "OVER": "위 기준 초과",
}

INCOME_SHORT = {"NONE": "소득 없음", "WAGE_UNDER": "근로소득 기준 이하", "UNDER": "기준 이하", "OVER": "기준 초과"}

CATEGORIES = {
    "INSURANCE": "보험료",
    "MEDICAL": "의료비",
    "EDUCATION": "교육비",
    "CARD": "신용카드 등",
    "DONATION": "기부금",
    "PENSION": "연금저축 등",
    "HOUSING": "주택자금·월세",
}

SUB_TYPES = {
    "INS_GENERAL": ("INSURANCE", "보장성 보험"),
    "INS_DISABLED": ("INSURANCE", "장애인전용 보장성 보험"),
    "MED_GENERAL": ("MEDICAL", "의료비"),
    "MED_INFERTILITY": ("MEDICAL", "난임시술비"),
    "MED_PREMATURE": ("MEDICAL", "미숙아·선천성이상아"),
    "MED_POSTNATAL": ("MEDICAL", "산후조리원"),
    "MED_GLASSES": ("MEDICAL", "안경·콘택트렌즈"),
    "EDU_GENERAL": ("EDUCATION", "교육비"),
    "EDU_PRESCHOOL": ("EDUCATION", "취학전 아동"),
    "EDU_SCHOOL": ("EDUCATION", "초·중·고"),
    "EDU_UNIFORM": ("EDUCATION", "교복 구입비"),
    "EDU_FIELD": ("EDUCATION", "현장체험학습비"),
    "EDU_UNIV": ("EDUCATION", "대학교"),
    "EDU_GRAD": ("EDUCATION", "대학원"),
    "EDU_DISABLED": ("EDUCATION", "장애인 특수교육비"),
    "EDU_LOAN": ("EDUCATION", "학자금 대출 상환"),
    "CARD_CREDIT": ("CARD", "신용카드"),
    "CARD_DEBIT": ("CARD", "직불·체크카드"),
    "CARD_CASH": ("CARD", "현금영수증"),
    "DON_POLITICAL": ("DONATION", "정치자금 기부금"),
    "DON_SPECIAL": ("DONATION", "특례기부금"),
    "DON_ESOP": ("DONATION", "우리사주조합 기부금"),
    "DON_GENERAL": ("DONATION", "일반기부금(종교단체 외)"),
    "DON_RELIGIOUS": ("DONATION", "일반기부금(종교단체)"),
    "PENSION_SAVING": ("PENSION", "연금저축"),
    "PENSION_RETIRE": ("PENSION", "퇴직연금"),
    "HOUSING_RENT_LOAN": ("HOUSING", "주택임차차입금"),
    "HOUSING_MORTGAGE": ("HOUSING", "장기주택저당차입금"),
    "HOUSING_SAVING": ("HOUSING", "주택마련저축"),
    "HOUSING_RENT": ("HOUSING", "월세"),
}

RETURN_STATUS = {
    "NOT_STARTED": "시작 전",
    "UPLOADED": "자료 업로드됨",
    "WAITING_RESPONSE": "직원 확인 필요",
    "READY": "제출 가능",
    "SUBMITTED": "제출 완료(HR 검토 중)",
    "CONFIRMED": "검토 확정",
}

RESULT_LABELS = {"PASS": "공제 가능", "FAIL": "공제 불가", "REVIEW": "확인 필요"}
RESULT_ICONS = {"PASS": "✓", "FAIL": "✕", "REVIEW": "!"}

FINDING_STATUS = {
    "OPEN": "응답 필요",
    "ACCEPTED": "공제 제외 동의",
    "CORRECTED": "정보 수정 중",
    "DISPUTED": "이의 제기(HR 검토 중)",
    "HR_REJECTED": "HR 기각 · 다시 선택 필요",
    "RESOLVED": "HR 처리 완료",
    "OBSOLETE": "재검토로 해소",
}

DOC_STATUS = {
    "REQUESTED": "제출 필요",
    "SUBMITTED": "제출됨(HR 확인 중)",
    "APPROVED": "승인",
    "REJECTED": "반려(재제출 필요)",
    "NOT_APPLICABLE": "해당 없음",
}

# 추가 확인 질문 (답변에 따라 REQUIRE_DOC 규칙이 증빙을 요청한다)
# 맞벌이 부부 중복 인적공제 확인
SPOUSE_WORKING_KEY = "spouse_working"
SPOUSE_CONFIRM_KEY = "spouse_no_dup_confirmed"

# 주택 보유 현황 (주택임차차입금/장기주택저당차입금 중복 방지)
HOME_OWNED_KEY = "home_owned_yearend"
HOME_OWNED = {"NONE": "무주택", "ONE": "1주택", "MULTI": "2주택 이상"}

QUESTIONS = [
    (SPOUSE_WORKING_KEY, "배우자도 근로소득 등이 있어 따로 연말정산을 하나요? (맞벌이)"),
    ("joined_midyear", "올해 중도에 입사해서 종전 근무지 소득이 있나요?"),
    ("family_no_consent", "자료 제공에 동의하지 않아 간소화 자료가 없는 부양가족이 있나요?"),
    ("extra_education", "간소화 자료에 없는 교육비(어린이집·학원·해외 학교 등)가 있나요?"),
    ("school_uniform", "간소화 자료에 없는 교복 구입비나 현장체험학습비가 있나요?"),
    ("extra_donation", "간소화 자료에 없는 기부금이 있나요?"),
    ("glasses", "간소화 자료에 없는 안경·콘택트렌즈 구입비가 있나요?"),
    ("postnatal", "간소화 자료에 없는 산후조리원 비용이 있나요?"),
    ("monthly_rent", "월세 세액공제를 신청하나요?"),
    ("housing_loan", "간소화 자료에 없는 주택임차차입금 원리금 상환액이 있나요?"),
    ("single_parent", "한부모 공제를 신청하나요?"),
]


def won(value):
    if value is None:
        return "-"
    return f"{int(value):,}원"
