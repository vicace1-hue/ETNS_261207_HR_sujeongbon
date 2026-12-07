"""통합 테스트: 업로드 → 파싱 → 검토 → 응답 → 증빙 → 제출 → HR 확정, 그리고 PRD 10.1 인수 기준."""
import io
import os
import re

import pytest
from sqlalchemy import text

from make_sample_pdf import SAMPLE, build_pdf

from app.extensions import db
from app.models import AuditLog, DeductionItem, Dependent, DocFile, DocRequest, Finding, TaxReturn, User

from .conftest import login, logout

# 하이픈 형태로 검사한다 (해시 16진수 문자열에 우연히 13자리 숫자가 나와 오탐이 생길 수 있음).
# 샘플의 가상 주민번호 뒷자리(1234567/2234567)는 아래에서 따로 검사한다.
RRN_FULL = re.compile(rb"\d{6}-[1-8]\d{6}")


def upload(client, data, password=None, name="nts.pdf"):
    form = {"pdfs": (io.BytesIO(data), name)}
    if password:
        form["pdf_password"] = password
    return client.post("/me/upload", data=form, content_type="multipart/form-data", follow_redirects=True)


def start(client, emp="E1001"):
    login(client, emp)
    client.post("/me/consent", data={"agree": "yes"})


RELATIONS = {"김영희": "SPOUSE", "홍민준": "LINEAL_DESCENDANT", "홍서연": "LINEAL_DESCENDANT",
             "홍판서": "LINEAL_ASCENDANT", "이순자": "LINEAL_ASCENDANT", "홍미진": "SIBLING"}


def family_form(tr, overrides=None, answers=None):
    form = {}
    for d in tr.dependents:
        p = f"d{d.id}_"
        form[p + "relation"] = d.relation if d.relation == "SELF" else RELATIONS.get(d.name, "UNKNOWN")
        if d.relation != "SELF":
            form[p + "income"] = "NONE"
            form[p + "together"] = "on"
            if d.name != "홍미진":
                form[p + "basic"] = "on"
            if d.name in ("홍민준", "홍서연"):
                form[p + "child"] = "on"
    form.update(overrides or {})
    for k, v in (answers or {}).items():
        form["q_" + k] = "yes" if v else "no"
    return form


def get_tr(app, emp="E1001"):
    u = User.query.filter_by(emp_no=emp).first()
    return TaxReturn.query.filter_by(user_id=u.id).first()


def test_parse_totals_match_sample(app, client):
    start(client)
    r = upload(client, build_pdf())
    assert "공제 항목 13건" in r.get_data(as_text=True)
    with app.app_context():
        tr = get_tr(app)
        expected = sum(t for _, people in SAMPLE for *_, t in people)
        assert sum(i.amount for i in tr.items) == expected
        assert len(tr.dependents) == 7
        self_dep = next(d for d in tr.dependents if d.relation == "SELF")
        assert self_dep.name == "홍길동"
        assert not tr.name_mismatch


def test_password_pdf(app, client):
    start(client)
    data = build_pdf(password="pw1234")
    r = upload(client, data)
    assert "비밀번호" in r.get_data(as_text=True)
    r = upload(client, data, password="pw1234")
    assert "공제 항목 13건" in r.get_data(as_text=True)


def test_reject_non_pdf_and_wrong_year(app, client):
    start(client)
    r = upload(client, b"hello", name="fake.pdf")
    assert "PDF 파일이 아닙니다" in r.get_data(as_text=True) or "일치하지 않습니다" in r.get_data(as_text=True)
    r = upload(client, build_pdf(year=2025))
    assert "2025년 귀속 자료" in r.get_data(as_text=True)


def test_name_mismatch_creates_review(app, client):
    start(client, "E1002")   # 김영희 계정으로 홍길동 자료 업로드
    upload(client, build_pdf())
    with app.app_context():
        tr = get_tr(app, "E1002")
        assert tr.name_mismatch


def full_flow(app, client):
    start(client)
    upload(client, build_pdf())
    with app.app_context():
        tr = get_tr(app)
        form = family_form(tr, answers={"extra_education": True})
    r = client.post("/me/family", data=form, follow_redirects=True)
    assert r.status_code == 200
    return r


def test_review_results_match_prd_examples(app, client):
    full_flow(app, client)
    with app.app_context():
        tr = get_tr(app)
        fails = {(f.dependent.name if f.dependent else None, f.rule_code) for f in tr.active_findings()
                 if f.effective_result == "FAIL"}
        assert ("홍판서", "R-PER-ASC") in fails          # 아버지 만 58세
        assert ("홍서연", "R-CHD-AGE") in fails          # 자녀 만 6세 자녀세액공제
        assert ("이순자", "R-EDU-01") in fails           # 어머니 대학 교육비
        assert ("홍미진", "R-CARD-01") in fails          # 여동생 카드
        assert ("홍판서", "R-INS-01") in fails           # 기본공제 불가자의 보험료
        assert tr.status == "WAITING_RESPONSE"
        assert any(d.doc_type == "EDU_CERT" for d in tr.doc_requests)


def test_submit_blocked_until_all_answered_then_hr_confirms(app, client):
    full_flow(app, client)
    r = client.get("/me/results")
    assert b'<button class="btn primary" disabled>' in r.data
    assert client.post("/me/submit", data={"pledge": "yes"}, follow_redirects=True).status_code == 200
    with app.app_context():
        tr = get_tr(app)
        assert tr.status == "WAITING_RESPONSE"
        open_ids = [f.id for f in tr.active_findings() if f.needs_response]
        doc_ids = [d.id for d in tr.doc_requests if d.needs_action]
    for fid in open_ids:
        client.post(f"/me/findings/{fid}/respond", data={"action": "ACCEPT"})
    # 이의 제기 하나
    with app.app_context():
        target = next(f for f in get_tr(app).active_findings() if f.rule_code == "R-EDU-01")
        tid = target.id
    client.post(f"/me/findings/{tid}/respond", data={"action": "DISPUTE", "message": "장애인 특수교육비입니다"})
    for did in doc_ids:
        client.post(f"/me/docs/{did}/upload", data={"file": (io.BytesIO(b"%PDF-1.4 test"), "cert.pdf")},
                    content_type="multipart/form-data")
    with app.app_context():
        tr = get_tr(app)
        # 이의 제기된 건은 응답 완료로 본다
        assert tr.status == "READY", [(f.title, f.status) for f in tr.active_findings() if f.needs_response]
    r = client.post("/me/submit", data={"pledge": "yes"}, follow_redirects=True)
    assert "제출을 마쳤습니다" in r.get_data(as_text=True)
    logout(client)

    login(client, "hr01")
    with app.app_context():
        tr_id = get_tr(app).id
        doc_id = DocRequest.query.filter_by(tax_return_id=tr_id, status="SUBMITTED").first().id
    r = client.post(f"/hr/returns/{tr_id}/confirm", follow_redirects=True)
    assert "확정할 수 있습니다" in r.get_data(as_text=True)    # 이의·증빙 미처리
    client.post(f"/hr/findings/{tid}/decide", data={"decision": "ACCEPT", "message": "확인했습니다"})
    client.post(f"/hr/docs/{doc_id}/review", data={"decision": "APPROVE"})
    r = client.post(f"/hr/returns/{tr_id}/confirm", follow_redirects=True)
    assert "검토를 확정했습니다" in r.get_data(as_text=True)
    with app.app_context():
        tr = db.session.get(TaxReturn, tr_id)
        assert tr.status == "CONFIRMED"
        assert db.session.get(Finding, tid).effective_result == "PASS"
    r = client.get(f"/hr/export.csv?year=2026")
    assert r.status_code == 200 and "홍길동" in r.data.decode("utf-8-sig")


def test_no_rrn_or_pdf_stored_anywhere(app, client, tmp_path, caplog):
    caplog.set_level("DEBUG")
    full_flow(app, client)
    with app.app_context():
        db.session.remove()
        db.engine.dispose()
    db_bytes = b""
    for name in os.listdir(tmp_path):
        p = tmp_path / name
        if p.is_file():
            db_bytes += p.read_bytes()
    assert not RRN_FULL.search(db_bytes)
    assert b"1234567" not in db_bytes and b"2234567" not in db_bytes
    assert not re.search(r"\d{6}-?[1-8]\d{6}", caplog.text)
    # 업로드 폴더에 PDF(평문)가 남지 않는다
    for root, _, files in os.walk(tmp_path):
        for fn in files:
            assert not (open(os.path.join(root, fn), "rb").read(5) == b"%PDF-"), fn
    # 기부처·병원 이름도 저장하지 않는다
    assert "가상교회".encode() not in db_bytes and "가상병원".encode() not in db_bytes


def test_idor_blocked(app, client):
    full_flow(app, client)
    with app.app_context():
        tr = get_tr(app)
        fid = tr.findings[0].id
        did = tr.doc_requests[0].id
    logout(client)
    start(client, "E1002")
    assert client.post(f"/me/findings/{fid}/respond", data={"action": "ACCEPT"}).status_code == 403
    assert client.post(f"/me/docs/{did}/na").status_code == 403
    assert client.get(f"/hr/returns/{tr.id}").status_code == 403


def test_sensitive_doc_deleted_after_hr_approval(app, client):
    full_flow(app, client)
    with app.app_context():
        tr = get_tr(app)
        mom = next(d for d in tr.dependents if d.name == "이순자")
        form = family_form(tr, {f"d{mom.id}_disabled": "on"})
    client.post("/me/family", data=form)
    with app.app_context():
        req = DocRequest.query.filter_by(doc_type="DISABLED_CERT").first()
        assert req and req.sensitive
        rid = req.id
    client.post(f"/me/docs/{rid}/upload", data={"file": (io.BytesIO(b"\x89PNG\r\n\x1a\nxx"), "c.png")},
                content_type="multipart/form-data")
    with app.app_context():
        f = DocFile.query.filter_by(doc_request_id=rid).first()
        path = os.path.join(app.config["UPLOAD_DIR"], f.stored_name)
        assert os.path.exists(path)
        assert not open(path, "rb").read().startswith(b"\x89PNG")   # 암호화 저장
    logout(client)
    login(client, "hr01")
    client.post(f"/hr/docs/{rid}/review", data={"decision": "APPROVE"})
    with app.app_context():
        f = DocFile.query.filter_by(doc_request_id=rid).first()
        assert f.deleted_at is not None and not os.path.exists(path)
        assert Dependent.query.filter_by(name="이순자").first().disabled_verified_at is not None
        assert AuditLog.query.filter_by(action="FILE_DELETE").count() == 1


def test_rule_change_reflected_without_code_change(app, client):
    full_flow(app, client)
    logout(client)
    login(client, "admin")
    with app.app_context():
        from app.models import Rule
        rule = Rule.query.filter_by(tax_year=2026, code="R-PER-ASC").first()
        rid = rule.id
    client.post(f"/admin/rules/2026/edit/{rid}", data={
        "code": "R-PER-ASC", "title": "직계존속 나이 요건", "rule_type": "AGE_LIMIT", "category": "PERSONAL",
        "params_json": '{"applies_to":"BASIC","relations":["LINEAL_ASCENDANT"],"min_age":55,"disabled_exempt":true}',
        "message_template": "x", "legal_basis": "", "is_active": "on", "reason": "테스트"})
    logout(client)
    login(client, "hr01")
    with app.app_context():
        tr_id = get_tr(app).id
    client.post(f"/hr/returns/{tr_id}/rereview")
    with app.app_context():
        tr = db.session.get(TaxReturn, tr_id)
        assert not [f for f in tr.active_findings() if f.rule_code == "R-PER-ASC" and f.effective_result == "FAIL"]


def test_hr_cannot_process_own_return(app, client):
    start(client, "hr01")
    upload(client, build_pdf())
    with app.app_context():
        tr_id = get_tr(app, "hr01").id
    assert client.post(f"/hr/returns/{tr_id}/rereview").status_code == 403


def test_login_lockout_and_audit_append_only(app, client):
    for _ in range(5):
        login(client, "E1001", "wrong-password")
    r = login(client, "E1001")
    assert r.status_code == 403
    with app.app_context():
        with pytest.raises(Exception):
            db.session.execute(text("DELETE FROM audit_logs"))
            db.session.commit()
        db.session.rollback()
        with pytest.raises(Exception):
            db.session.execute(text("UPDATE audit_logs SET action='X'"))
            db.session.commit()


def test_mail_body_has_no_personal_data():
    from app.services.notify import MAIL_BODY
    assert "{url}" in MAIL_BODY and "원" not in MAIL_BODY.replace("원하", "")


def test_all_pages_render(app, client):
    full_flow(app, client)
    for path in ["/me/", "/me/consent", "/me/upload", "/me/items", "/me/family", "/me/results", "/me/docs"]:
        assert client.get(path).status_code == 200, path
    logout(client)
    login(client, "hr01")
    with app.app_context():
        rid = get_tr(app).id
    for path in ["/hr/", "/hr/returns", f"/hr/returns/{rid}", "/hr/disputes", "/hr/docs", "/hr/export.csv"]:
        assert client.get(path).status_code == 200, path
    logout(client)
    login(client, "admin")
    with app.app_context():
        from app.models import Rule
        rule_id = Rule.query.first().id
    for path in ["/admin/years", "/admin/rules/2026", f"/admin/rules/2026/edit/{rule_id}", "/admin/rules/2026/new",
                 "/admin/users", "/admin/audit"]:
        assert client.get(path).status_code == 200, path
    assert client.get("/hr/").status_code == 403


def _answer_all_and_dispute_one(app, client, rule_code="R-EDU-01"):
    """모든 FAIL에 동의하고 하나만 이의 제기, 증빙은 제출한 뒤 제출 완료까지 진행."""
    full_flow(app, client)
    with app.app_context():
        tr = get_tr(app)
        target = next(f.id for f in tr.active_findings() if f.rule_code == rule_code)
        others = [f.id for f in tr.active_findings() if f.needs_response and f.id != target]
        docs = [d.id for d in tr.doc_requests if d.needs_action]
    for fid in others:
        client.post(f"/me/findings/{fid}/respond", data={"action": "ACCEPT"})
    client.post(f"/me/findings/{target}/respond", data={"action": "DISPUTE", "message": "특수교육비입니다"})
    for did in docs:
        client.post(f"/me/docs/{did}/upload", data={"file": (io.BytesIO(b"%PDF-1.4 x"), "a.pdf")},
                    content_type="multipart/form-data")
    client.post("/me/submit", data={"pledge": "yes"})
    with app.app_context():
        assert get_tr(app).status == "SUBMITTED"
    return target, docs


def test_rejected_dispute_employee_can_reinquire_or_accept(app, client):
    target, _ = _answer_all_and_dispute_one(app, client)
    logout(client)
    login(client, "hr01")
    client.post(f"/hr/findings/{target}/decide", data={"decision": "REJECT", "message": "직계존속 대학 교육비입니다"})
    logout(client)

    login(client, "E1001")
    with app.app_context():
        tr = get_tr(app)
        f = db.session.get(Finding, target)
        assert f.status == "HR_REJECTED" and f.needs_response
        assert tr.status == "WAITING_RESPONSE"           # 제출 상태가 풀려 다시 응답 가능
    html = client.get("/me/results").get_data(as_text=True)
    assert "HR 기각 · 다시 선택 필요" in html and "직계존속 대학 교육비입니다" in html and "재문의" in html
    assert b'disabled>' in client.get("/me/results").data   # 응답 전에는 제출 불가

    # 1) 내용 없이 재문의 → 거부
    client.post(f"/me/findings/{target}/respond", data={"action": "REINQUIRE"})
    with app.app_context():
        assert db.session.get(Finding, target).status == "HR_REJECTED"
    # 2) 재문의 → HR 대기열로
    client.post(f"/me/findings/{target}/respond", data={"action": "REINQUIRE", "message": "증명서를 다시 확인해 주세요"})
    with app.app_context():
        f = db.session.get(Finding, target)
        assert f.status == "DISPUTED" and f.inquiry_count == 2
    logout(client)
    login(client, "hr01")
    assert "재문의 1회" in client.get("/hr/disputes").get_data(as_text=True)
    client.post(f"/hr/findings/{target}/decide", data={"decision": "REJECT", "message": "다시 확인했으나 불가"})
    logout(client)
    # 3) 공제 제외 동의 → 제출 가능
    login(client, "E1001")
    client.post(f"/me/findings/{target}/respond", data={"action": "ACCEPT"})
    with app.app_context():
        assert db.session.get(Finding, target).status == "ACCEPTED"
        assert get_tr(app).status == "READY"


def test_rejected_doc_employee_can_reinquire_or_accept_exclusion(app, client):
    _, docs = _answer_all_and_dispute_one(app, client)
    did = docs[0]
    logout(client)
    login(client, "hr01")
    client.post(f"/hr/docs/{did}/review", data={"decision": "REJECT", "reason": "발급기관 직인이 없습니다"})
    logout(client)

    login(client, "E1001")
    html = client.get("/me/docs").get_data(as_text=True)
    assert "발급기관 직인이 없습니다" in html and "파일 없이 재문의" in html and "공제 제외에 동의" in html
    client.post(f"/me/docs/{did}/reinquire", data={"message": "직인 있는 원본입니다. 2쪽을 확인해 주세요"})
    with app.app_context():
        req = db.session.get(DocRequest, did)
        assert req.status == "SUBMITTED"
        assert [m.kind for m in req.messages] == ["SUBMIT", "HR_REJECT", "REINQUIRE"]
    logout(client)
    login(client, "hr01")
    assert "직인 있는 원본입니다" in client.get("/hr/docs").get_data(as_text=True)
    client.post(f"/hr/docs/{did}/review", data={"decision": "REJECT", "reason": "여전히 확인 불가"})
    logout(client)
    login(client, "E1001")
    client.post(f"/me/docs/{did}/na")
    with app.app_context():
        req = db.session.get(DocRequest, did)
        assert req is None or req.status == "NOT_APPLICABLE"


def test_legacy_rejected_dispute_is_migrated(app, client):
    """기능 추가 전 방식으로 기각되어 ACCEPTED 로 저장된 항목도 다시 선택할 수 있어야 한다."""
    from app import migrate_legacy_rejections
    from app.models import FindingResponse
    target, _ = _answer_all_and_dispute_one(app, client)
    with app.app_context():
        f = db.session.get(Finding, target)
        hr = User.query.filter_by(emp_no="hr01").first()
        db.session.add(FindingResponse(finding_id=f.id, author_id=hr.id, author_role="HR",
                                       response_type="HR_REJECT", message="옛 방식 기각"))
        f.status = "ACCEPTED"          # 예전 코드의 동작
        db.session.commit()
        migrate_legacy_rejections()
        assert db.session.get(Finding, target).status == "HR_REJECTED"
        assert get_tr(app).status == "WAITING_RESPONSE"
    html = client.get("/me/results").get_data(as_text=True)
    assert "HR 기각 · 다시 선택 필요" in html and 'value="REINQUIRE"' in html


@pytest.mark.passwordless
def test_passwordless_login_test_mode(app, client):
    r = client.get("/login")
    html = r.get_data(as_text=True)
    assert 'type="password"' not in html and "테스트 버전" in html
    r = client.post("/login", data={"emp_no": "E1001"}, follow_redirects=True)
    assert "내 연말정산" in r.get_data(as_text=True)
    logout(client)
    r = client.post("/login", data={"emp_no": "NOPE"})
    assert r.status_code == 401


def test_security_headers_and_login_required(client):
    r = client.get("/me/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    r = client.get("/login")
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "DENY"


def test_spouse_dup_confirmation_flow(app, client):
    start(client)
    upload(client, build_pdf())
    with app.app_context():
        tr = get_tr(app)
        form = family_form(tr, answers={"spouse_working": True})
    html = client.get("/me/family").get_data(as_text=True)
    assert "중복으로 인적공제" in html and 'name="q_spouse_no_dup_confirmed"' in html
    client.post("/me/estimate-band", data={"salary_band": "S3"})
    client.post("/me/family", data=form)
    with app.app_context():
        tr = get_tr(app)
        f = next(x for x in tr.active_findings() if x.rule_code == "R-PER-SPDUP")
        assert f.result == "REVIEW" and f.needs_response
        assert tr.answers.get("salary_band") == "S3"      # 부양가족 저장 시 급여 구간이 지워지지 않음
    form["q_spouse_no_dup_confirmed"] = "yes"
    client.post("/me/family", data=form)
    with app.app_context():
        tr = get_tr(app)
        f = next(x for x in tr.active_findings() if x.rule_code == "R-PER-SPDUP")
        assert f.result == "PASS" and not f.needs_response
    # 맞벌이 '아니요'면 확인란 값은 저장하지 않는다
    form["q_spouse_working"] = "no"
    client.post("/me/family", data=form)
    with app.app_context():
        tr = get_tr(app)
        assert tr.answers["spouse_no_dup_confirmed"] is False
        assert not [x for x in tr.active_findings() if x.rule_code == "R-PER-SPDUP"]


def test_hr_dispute_history_keeps_past_records(app, client):
    """처리한 이의 제기는 대기열에서 빠지지만 '이전 기록'에서 대화 전체와 처리 담당자를 볼 수 있다."""
    target, _ = _answer_all_and_dispute_one(app, client)
    logout(client)
    login(client, "hr01")
    html = client.get("/hr/disputes").get_data(as_text=True)
    assert "특수교육비입니다" in html and "대기 중 <b>1</b>" in html

    client.post(f"/hr/findings/{target}/decide", data={"decision": "REJECT", "message": "직계존속 대학 교육비입니다"})
    html = client.get("/hr/disputes").get_data(as_text=True)
    assert "대기 중 <b>0</b>" in html and "특수교육비입니다" not in html

    hist = client.get("/hr/disputes?view=history").get_data(as_text=True)
    assert "특수교육비입니다" in hist and "직계존속 대학 교육비입니다" in hist     # 직원 이의 + HR 답변
    assert "HR (박인사)" in hist                                                # 처리 담당자
    assert "다시 선택 필요" in hist                                              # 현재 상태
    assert "홍길동" in client.get("/hr/disputes?view=history&q=E1001").get_data(as_text=True)
    assert "검색 결과가 없습니다" in client.get("/hr/disputes?view=history&q=없는사람").get_data(as_text=True)

    # 직원이 재문의 → 다시 대기열로, 처리 후 이전 기록에 2회 문의가 모두 남는다
    logout(client)
    login(client, "E1001")
    client.post(f"/me/findings/{target}/respond", data={"action": "REINQUIRE", "message": "장애인 특수교육입니다"})
    logout(client)
    login(client, "hr01")
    assert "장애인 특수교육입니다" in client.get("/hr/disputes").get_data(as_text=True)
    client.post(f"/hr/findings/{target}/decide", data={"decision": "ACCEPT", "message": "증빙 확인, 인정합니다"})
    hist = client.get("/hr/disputes?view=history").get_data(as_text=True)
    for msg in ("특수교육비입니다", "직계존속 대학 교육비입니다", "장애인 특수교육입니다", "증빙 확인, 인정합니다"):
        assert msg in hist
    assert "재문의 1회" in hist

    # 직원 화면에는 HR 담당자 이름을 표시하지 않는다
    logout(client)
    login(client, "E1001")
    assert "박인사" not in client.get("/me/results").get_data(as_text=True)


def test_hr_doc_history_keeps_approve_and_reject_records(app, client):
    """증빙을 반려했다가 재제출 후 승인하면 '승인·반려 기록'에 두 건이 모두 남는다."""
    full_flow(app, client)
    with app.app_context():
        doc = next(d.id for d in get_tr(app).doc_requests if d.doc_type == "EDU_CERT")
    client.post(f"/me/docs/{doc}/upload", data={"file": (io.BytesIO(b"%PDF-1.4 x"), "a.pdf")},
                content_type="multipart/form-data")
    logout(client)
    login(client, "hr01")
    assert "대기 중 <b>1</b>" in client.get("/hr/docs").get_data(as_text=True)
    client.post(f"/hr/docs/{doc}/review", data={"decision": "REJECT", "reason": "학원 영수증이 아닙니다"})
    logout(client)
    login(client, "E1001")
    client.post(f"/me/docs/{doc}/upload", data={"file": (io.BytesIO(b"%PDF-1.4 y"), "b.pdf"), "message": "다시 냅니다"},
                content_type="multipart/form-data")
    logout(client)
    login(client, "hr01")
    client.post(f"/hr/docs/{doc}/review", data={"decision": "APPROVE"})

    assert "대기 중 <b>0</b>" in client.get("/hr/docs").get_data(as_text=True)
    hist = client.get("/hr/docs?view=history").get_data(as_text=True)
    assert "승인·반려 기록 <b>2</b>" in hist
    assert "학원 영수증이 아닙니다" in hist and "박인사" in hist and "교육비 납입증명서" in hist
    assert hist.count('class="badge r-pass">승인') == 1 and hist.count('class="badge r-fail">반려') == 1
    # 전체 기록: 제출 → 반려 → 재제출(메모) → 승인
    for word in ("제출", "재제출", "다시 냅니다"):
        assert word in hist
    only_rejects = client.get("/hr/docs?view=history&result=HR_REJECT").get_data(as_text=True)
    assert 'r-fail">반려' in only_rejects and 'r-pass">승인' not in only_rejects
    assert "검색 결과가 없습니다" in client.get("/hr/docs?view=history&q=없는사람").get_data(as_text=True)
    assert "홍길동" in client.get("/hr/docs?view=history&q=E1001").get_data(as_text=True)

    logout(client)
    login(client, "E1001")
    mine = client.get("/me/docs").get_data(as_text=True)
    assert "승인" in mine and "박인사" not in mine          # 직원 화면에는 담당자 이름 없음


def test_legacy_doc_approval_is_backfilled(app):
    from app import backfill_doc_approvals
    from app.models import DocMessage, now
    with app.app_context():
        u = User.query.filter_by(emp_no="E1001").first()
        hr = User.query.filter_by(emp_no="hr01").first()
        tr = TaxReturn(user_id=u.id, tax_year=2026)
        db.session.add(tr)
        db.session.flush()
        req = DocRequest(tax_return_id=tr.id, dkey="D-EDU", doc_type="EDU_CERT", doc_name="교육비 납입증명서",
                         status="APPROVED", reviewed_by=hr.id, reviewed_at=now())
        db.session.add(req)
        db.session.commit()
        backfill_doc_approvals()
        backfill_doc_approvals()            # 두 번 돌려도 한 번만 채운다
        msgs = DocMessage.query.filter_by(doc_request_id=req.id).all()
        assert [(m.kind, m.author_id) for m in msgs] == [("HR_APPROVE", hr.id)]
