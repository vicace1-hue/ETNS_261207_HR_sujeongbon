"""데이터 모델.

민감정보 수집 금지 원칙(PRD 4.2): 주민등록번호, 진료 내역, 카드번호, 기부처(종교단체)명,
장애 상세 정보를 담을 컬럼은 존재하지 않는다.
"""
import json
from datetime import datetime

from flask_login import UserMixin
from sqlalchemy import UniqueConstraint

from .extensions import db


def now():
    return datetime.now()


class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    emp_no = db.Column(db.String(30), unique=True, nullable=False)
    name = db.Column(db.String(50), nullable=False)
    department = db.Column(db.String(100))
    email = db.Column(db.String(200))
    password_hash = db.Column(db.String(255), nullable=False)
    must_change_pw = db.Column(db.Boolean, default=True, nullable=False)
    failed_login_count = db.Column(db.Integer, default=0, nullable=False)
    locked_until = db.Column(db.DateTime)
    active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=now)
    updated_at = db.Column(db.DateTime, default=now, onupdate=now)

    roles = db.relationship("UserRole", cascade="all, delete-orphan", lazy="selectin")

    @property
    def is_active(self):
        return bool(self.active)

    @property
    def role_set(self):
        return {r.role for r in self.roles}

    def has_role(self, *roles):
        return bool(self.role_set & set(roles))


class UserRole(db.Model):
    __tablename__ = "user_roles"
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    role = db.Column(db.String(20), primary_key=True)


class TaxYear(db.Model):
    __tablename__ = "tax_years"
    year = db.Column(db.Integer, primary_key=True)
    status = db.Column(db.String(10), default="DRAFT", nullable=False)  # DRAFT / OPEN / CLOSED
    rules_locked = db.Column(db.Boolean, default=False, nullable=False)
    open_date = db.Column(db.Date)
    due_date = db.Column(db.Date)
    file_retention_until = db.Column(db.Date)

    rules = db.relationship("Rule", back_populates="tax_year_obj", cascade="all, delete-orphan",
                            order_by="Rule.code")


class Rule(db.Model):
    __tablename__ = "rules"
    __table_args__ = (UniqueConstraint("tax_year", "code"),)
    id = db.Column(db.Integer, primary_key=True)
    tax_year = db.Column(db.Integer, db.ForeignKey("tax_years.year"), nullable=False)
    code = db.Column(db.String(30), nullable=False)
    category = db.Column(db.String(20), nullable=False)
    rule_type = db.Column(db.String(30), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    params_json = db.Column(db.Text, nullable=False, default="{}")
    message_template = db.Column(db.Text, default="")
    legal_basis = db.Column(db.Text, default="")
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    tax_year_obj = db.relationship("TaxYear", back_populates="rules")
    histories = db.relationship("RuleHistory", cascade="all, delete-orphan", order_by="RuleHistory.id.desc()")

    @property
    def params(self):
        return json.loads(self.params_json or "{}")

    def to_dict(self):
        return {
            "code": self.code, "category": self.category, "rule_type": self.rule_type,
            "title": self.title, "params": self.params, "message_template": self.message_template,
            "legal_basis": self.legal_basis, "is_active": self.is_active,
        }


class RuleHistory(db.Model):
    __tablename__ = "rule_histories"
    id = db.Column(db.Integer, primary_key=True)
    rule_id = db.Column(db.Integer, db.ForeignKey("rules.id"), nullable=False)
    before_json = db.Column(db.Text)
    after_json = db.Column(db.Text)
    changed_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    reason = db.Column(db.Text, nullable=False)
    changed_at = db.Column(db.DateTime, default=now)

    changer = db.relationship("User")


class TaxReturn(db.Model):
    __tablename__ = "tax_returns"
    __table_args__ = (UniqueConstraint("user_id", "tax_year"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    tax_year = db.Column(db.Integer, db.ForeignKey("tax_years.year"), nullable=False)
    status = db.Column(db.String(20), default="NOT_STARTED", nullable=False)
    consent_at = db.Column(db.DateTime)
    answers_json = db.Column(db.Text, default="{}")
    family_confirmed_at = db.Column(db.DateTime)
    parse_version = db.Column(db.Integer, default=0, nullable=False)
    name_mismatch = db.Column(db.Boolean, default=False, nullable=False)
    evaluated_at = db.Column(db.DateTime)
    submitted_at = db.Column(db.DateTime)
    confirmed_at = db.Column(db.DateTime)
    confirmed_by = db.Column(db.Integer, db.ForeignKey("users.id"))

    user = db.relationship("User", foreign_keys=[user_id])
    dependents = db.relationship("Dependent", back_populates="tax_return", cascade="all, delete-orphan",
                                 order_by="Dependent.id")
    items = db.relationship("DeductionItem", back_populates="tax_return", cascade="all, delete-orphan",
                            order_by="DeductionItem.id")
    findings = db.relationship("Finding", back_populates="tax_return", cascade="all, delete-orphan",
                               order_by="Finding.id")
    doc_requests = db.relationship("DocRequest", back_populates="tax_return", cascade="all, delete-orphan",
                                   order_by="DocRequest.id")
    parse_jobs = db.relationship("ParseJob", cascade="all, delete-orphan", order_by="ParseJob.id.desc()")

    @property
    def answers(self):
        return json.loads(self.answers_json or "{}")

    @property
    def is_locked(self):
        return self.status in ("SUBMITTED", "CONFIRMED")

    def active_findings(self):
        return [f for f in self.findings if f.status != "OBSOLETE"]


class Dependent(db.Model):
    """본인 포함 인적사항. 주민등록번호는 저장하지 않고 생년월일·내외국인 구분만 남긴다."""
    __tablename__ = "dependents"
    id = db.Column(db.Integer, primary_key=True)
    tax_return_id = db.Column(db.Integer, db.ForeignKey("tax_returns.id"), nullable=False)
    relation = db.Column(db.String(30), default="UNKNOWN", nullable=False)
    name = db.Column(db.String(50), nullable=False)
    birth_date = db.Column(db.Date)
    is_foreigner = db.Column(db.Boolean, default=False, nullable=False)
    identity_hash = db.Column(db.String(64), index=True)   # HMAC(성명+생년월일): 사내 중복공제 탐지용
    income_band = db.Column(db.String(20))                 # NONE / WAGE_UNDER / UNDER / OVER / None(미입력)
    is_disabled = db.Column(db.Boolean, default=False, nullable=False)  # Y/N 만 저장
    disabled_verified_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    disabled_verified_at = db.Column(db.DateTime)
    lives_together = db.Column(db.Boolean, default=True, nullable=False)
    claimed_by_other = db.Column(db.Boolean, default=False, nullable=False)
    claim_basic = db.Column(db.Boolean, default=False, nullable=False)
    claim_child_credit = db.Column(db.Boolean, default=False, nullable=False)
    from_pdf = db.Column(db.Boolean, default=False, nullable=False)

    tax_return = db.relationship("TaxReturn", back_populates="dependents")
    items = db.relationship("DeductionItem", back_populates="dependent", cascade="all, delete-orphan")
    findings = db.relationship("Finding", back_populates="dependent", cascade="all, delete-orphan")
    doc_requests = db.relationship("DocRequest", back_populates="dependent", cascade="all, delete-orphan")

    @property
    def masked_id(self):
        if not self.birth_date:
            return "생년월일 미상"
        return self.birth_date.strftime("%Y-%m-%d")


class DeductionItem(db.Model):
    """공제 항목은 '부양가족 × 세부유형' 합계 금액만 저장한다 (지출처·진료내역·카드번호 미저장)."""
    __tablename__ = "deduction_items"
    id = db.Column(db.Integer, primary_key=True)
    tax_return_id = db.Column(db.Integer, db.ForeignKey("tax_returns.id"), nullable=False)
    dependent_id = db.Column(db.Integer, db.ForeignKey("dependents.id"), nullable=False)
    category = db.Column(db.String(20), nullable=False)
    sub_type = db.Column(db.String(30), nullable=False)
    amount = db.Column(db.Integer, nullable=False)
    source = db.Column(db.String(10), default="NTS_PDF", nullable=False)  # NTS_PDF / MANUAL
    parse_version = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=now)

    tax_return = db.relationship("TaxReturn", back_populates="items")
    dependent = db.relationship("Dependent", back_populates="items")

    @property
    def key(self):
        """재업로드해도 유지되는 항목 식별자."""
        if self.source == "MANUAL":
            return f"M{self.id}"
        return f"{self.dependent_id}:{self.category}:{self.sub_type}"


class Finding(db.Model):
    __tablename__ = "findings"
    id = db.Column(db.Integer, primary_key=True)
    tax_return_id = db.Column(db.Integer, db.ForeignKey("tax_returns.id"), nullable=False)
    dependent_id = db.Column(db.Integer, db.ForeignKey("dependents.id"))
    fkey = db.Column(db.String(120), nullable=False)
    item_key = db.Column(db.String(80))
    category = db.Column(db.String(20))
    rule_code = db.Column(db.String(30), nullable=False)
    result = db.Column(db.String(10), nullable=False)        # PASS / FAIL / REVIEW (엔진 판정)
    title = db.Column(db.String(200))
    reason = db.Column(db.Text)
    legal_basis = db.Column(db.Text)
    impact_amount = db.Column(db.Integer, default=0)
    status = db.Column(db.String(15), default="OPEN", nullable=False)
    overridden_result = db.Column(db.String(10))
    overridden_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    override_reason = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now)
    updated_at = db.Column(db.DateTime, default=now, onupdate=now)

    tax_return = db.relationship("TaxReturn", back_populates="findings")
    dependent = db.relationship("Dependent", back_populates="findings")
    responses = db.relationship("FindingResponse", cascade="all, delete-orphan", order_by="FindingResponse.id")

    @property
    def effective_result(self):
        return self.overridden_result or self.result

    @property
    def needs_response(self):
        if self.status == "HR_REJECTED":   # HR이 이의를 기각 → 직원이 다시 선택해야 함
            return True
        return self.effective_result in ("FAIL", "REVIEW") and self.status in ("OPEN", "CORRECTED")

    @property
    def last_hr_reply(self):
        return next((r for r in reversed(self.responses) if r.author_role == "HR"), None)

    @property
    def inquiry_count(self):
        return sum(1 for r in self.responses if r.response_type in ("DISPUTE", "COMMENT", "REINQUIRE"))


class FindingResponse(db.Model):
    __tablename__ = "finding_responses"
    id = db.Column(db.Integer, primary_key=True)
    finding_id = db.Column(db.Integer, db.ForeignKey("findings.id"), nullable=False)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    author_role = db.Column(db.String(20), nullable=False)
    response_type = db.Column(db.String(20), nullable=False)  # ACCEPT / CORRECT / DISPUTE / COMMENT / REINQUIRE / HR_ACCEPT / HR_REJECT / HR_OVERRIDE
    message = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now)

    author = db.relationship("User")


class DocRequest(db.Model):
    __tablename__ = "doc_requests"
    id = db.Column(db.Integer, primary_key=True)
    tax_return_id = db.Column(db.Integer, db.ForeignKey("tax_returns.id"), nullable=False)
    dependent_id = db.Column(db.Integer, db.ForeignKey("dependents.id"))
    dkey = db.Column(db.String(120), nullable=False)
    doc_type = db.Column(db.String(40), nullable=False)
    doc_name = db.Column(db.String(200), nullable=False)
    guide = db.Column(db.Text)
    trigger_rule_code = db.Column(db.String(30))
    sensitive = db.Column(db.Boolean, default=False, nullable=False)
    status = db.Column(db.String(20), default="REQUESTED", nullable=False)
    reject_reason = db.Column(db.Text)
    reviewed_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    reviewed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=now)

    tax_return = db.relationship("TaxReturn", back_populates="doc_requests")
    dependent = db.relationship("Dependent", back_populates="doc_requests")
    files = db.relationship("DocFile", cascade="all, delete-orphan", order_by="DocFile.id")
    messages = db.relationship("DocMessage", cascade="all, delete-orphan", order_by="DocMessage.id")

    @property
    def live_files(self):
        return [f for f in self.files if f.deleted_at is None]

    @property
    def needs_action(self):
        return self.status in ("REQUESTED", "REJECTED")


class DocMessage(db.Model):
    """증빙 요청에 대한 직원·HR 대화 (반려 사유, 재문의, 공제 제외 동의)."""
    __tablename__ = "doc_messages"
    id = db.Column(db.Integer, primary_key=True)
    doc_request_id = db.Column(db.Integer, db.ForeignKey("doc_requests.id"), nullable=False)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    author_role = db.Column(db.String(20), nullable=False)
    # HR_REJECT / HR_APPROVE / SUBMIT / ADD_FILE / RESUBMIT / REINQUIRE / ACCEPT_EXCLUSION / NOT_APPLICABLE
    kind = db.Column(db.String(20), nullable=False)
    message = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=now)

    author = db.relationship("User")
    request = db.relationship("DocRequest", viewonly=True)


class DocFile(db.Model):
    __tablename__ = "doc_files"
    id = db.Column(db.Integer, primary_key=True)
    doc_request_id = db.Column(db.Integer, db.ForeignKey("doc_requests.id"), nullable=False)
    stored_name = db.Column(db.String(64), nullable=False)
    original_ext = db.Column(db.String(10), nullable=False)
    size = db.Column(db.Integer, nullable=False)
    sha256 = db.Column(db.String(64), nullable=False)
    uploaded_at = db.Column(db.DateTime, default=now)
    deleted_at = db.Column(db.DateTime)
    delete_reason = db.Column(db.String(200))


class ParseJob(db.Model):
    __tablename__ = "parse_jobs"
    id = db.Column(db.Integer, primary_key=True)
    tax_return_id = db.Column(db.Integer, db.ForeignKey("tax_returns.id"), nullable=False)
    version = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(10), nullable=False)  # OK / PARTIAL / FAILED
    file_count = db.Column(db.Integer, default=0)
    page_count = db.Column(db.Integer, default=0)
    item_count = db.Column(db.Integer, default=0)
    error_code = db.Column(db.String(40))
    error_message = db.Column(db.Text)   # 민감정보 미포함
    created_at = db.Column(db.DateTime, default=now)


class AuditLog(db.Model):
    """INSERT 전용. UPDATE/DELETE 는 SQLite 트리거로 차단한다."""
    __tablename__ = "audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    occurred_at = db.Column(db.DateTime, default=now, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    action = db.Column(db.String(50), nullable=False)
    target_type = db.Column(db.String(30))
    target_id = db.Column(db.String(30))
    ip = db.Column(db.String(45))
    result = db.Column(db.String(10), default="OK")
    detail_json = db.Column(db.Text)

    user = db.relationship("User")


class Notification(db.Model):
    __tablename__ = "notifications"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    message = db.Column(db.String(300), nullable=False)
    link = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=now)
    read_at = db.Column(db.DateTime)
