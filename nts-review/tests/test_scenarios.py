"""samples/ 의 테스트용 PDF·계정 시나리오가 의도대로 동작하는지 확인한다 (README 안내와 일치해야 함)."""
import io

from make_test_pdfs import PDF_PASSWORD, build

from app.models import Finding  # noqa: F401
from app.seeds import create_user

from .conftest import PW, login


def _user(app, emp, name):
    with app.app_context():
        create_user(emp, name, PW, ["EMPLOYEE"], must_change=False)


def _start(client, emp):
    login(client, emp)
    client.post("/me/consent", data={"agree": "yes"})


def _upload(client, data, password=None):
    form = {"pdfs": (io.BytesIO(data), "t.pdf")}
    if password:
        form["pdf_password"] = password
    return client.post("/me/upload", data=form, content_type="multipart/form-data", follow_redirects=True)


def _tr(app, emp):
    from app.models import TaxReturn, User
    return TaxReturn.query.filter_by(user_id=User.query.filter_by(emp_no=emp).first().id).first()


def _family(app, emp, rel, child=(), answers=None):
    with app.app_context():
        tr = _tr(app, emp)
        form = {}
        for d in tr.dependents:
            p = f"d{d.id}_"
            form[p + "relation"] = "SELF" if d.relation == "SELF" else rel[d.name]
            if d.relation != "SELF":
                form[p + "income"] = "NONE" if rel[d.name] != "SPOUSE" else "OVER"
                form[p + "together"] = "on"
                if rel[d.name] != "SPOUSE":
                    form[p + "basic"] = "on"
                if d.name in child:
                    form[p + "child"] = "on"
        for k, v in (answers or {}).items():
            form["q_" + k] = "yes" if v else "no"
    return form


def test_housing_scenario_E1003(app, client):
    _user(app, "E1003", "이주택")
    _start(client, "E1003")
    r = _upload(client, build("test_2026_E1003_housing_pw.pdf"))
    assert "비밀번호" in r.get_data(as_text=True)
    _upload(client, build("test_2026_E1003_housing_pw.pdf"), PDF_PASSWORD)
    client.post("/me/family", data=_family(app, "E1003", {"정은비": "SPOUSE"}))
    with app.app_context():
        tr = _tr(app, "E1003")
        housing = {(i.dependent.name, i.sub_type): i.amount for i in tr.items if i.category == "HOUSING"}
        assert housing == {("이주택", "HOUSING_RENT_LOAN"): 1_800_000, ("이주택", "HOUSING_MORTGAGE"): 5_000_000,
                           ("이주택", "HOUSING_SAVING"): 2_400_000, ("이주택", "HOUSING_RENT"): 7_200_000,
                           ("정은비", "HOUSING_RENT"): 6_000_000}
        fails = [f for f in tr.active_findings() if f.effective_result == "FAIL"]
        assert [(f.dependent.name, f.rule_code) for f in fails if f.category == "HOUSING"] == [("정은비", "R-HOU-01")]
        self_id = next(d.id for d in tr.dependents if d.relation == "SELF")
    client.post("/me/items", data={"dependent_id": self_id, "sub_type": "HOUSING_RENT", "amount": "7200000"})
    with app.app_context():
        assert [f for f in _tr(app, "E1003").active_findings() if f.rule_code == "R-ITEM-DUP"]


def test_dual_income_couple_E1004_E1005(app, client):
    _user(app, "E1004", "박맞벌")
    _user(app, "E1005", "최배우")
    rel = {"최배우": "SPOUSE", "박맞벌": "SPOUSE", "박하늘": "LINEAL_DESCENDANT", "박바다": "LINEAL_DESCENDANT"}

    _start(client, "E1004")
    _upload(client, build("test_2026_E1004_dual_income.pdf"))
    client.post("/me/family", data=_family(app, "E1004", rel, child=("박하늘", "박바다"),
                                           answers={"spouse_working": True}))
    client.post("/logout")
    _start(client, "E1005")
    _upload(client, build("test_2026_E1005_dual_income_spouse.pdf"))
    client.post("/me/family", data=_family(app, "E1005", rel, answers={"spouse_working": True}))

    with app.app_context():
        for emp in ("E1004", "E1005"):
            codes = {(f.dependent.name if f.dependent else None, f.rule_code, f.result)
                     for f in _tr(app, emp).active_findings()}
            assert ("박하늘", "R-PER-DUP", "REVIEW") in codes, emp      # 사내 중복공제 의심
            assert (None, "R-PER-SPDUP", "REVIEW") in codes, emp        # 배우자 중복 인적공제 확인
        codes = {(f.dependent.name if f.dependent else None, f.rule_code) for f in _tr(app, "E1004").active_findings()
                 if f.effective_result == "FAIL"}
        assert ("박바다", "R-CHD-AGE") in codes                          # 만 7세 자녀세액공제 불가


def test_wrong_year_pdf_rejected(app, client):
    _start(client, "E1001")
    r = _upload(client, build("test_2025_E1001_wrong_year.pdf"))
    assert "2025년 귀속 자료입니다" in r.get_data(as_text=True)
