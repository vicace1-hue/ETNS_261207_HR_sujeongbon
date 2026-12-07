import json
from datetime import date
from pathlib import Path

from werkzeug.security import generate_password_hash

from .extensions import db
from .models import Rule, TaxYear, User, UserRole
from .seed_rules import RULES_2026

DEMO_FILE = Path(__file__).resolve().parent.parent / "seeds" / "demo_users.json"


def seed_rules(year=2026):
    ty = db.session.get(TaxYear, year)
    if ty is None:
        ty = TaxYear(year=year, status="OPEN", open_date=date(year + 1, 1, 15), due_date=date(year + 1, 2, 10),
                     file_retention_until=date(year + 1, 6, 30))
        db.session.add(ty)
    existing = {r.code for r in Rule.query.filter_by(tax_year=year)}
    for r in RULES_2026:
        if r["code"] in existing:
            continue
        db.session.add(Rule(tax_year=year, code=r["code"], category=r["category"], rule_type=r["rule_type"],
                            title=r["title"], params_json=json.dumps(r["params"], ensure_ascii=False),
                            message_template=r.get("message_template", ""), legal_basis=r.get("legal_basis", "")))
    db.session.commit()


def create_user(emp_no, name, password, roles, department="", email="", must_change=True):
    user = User.query.filter_by(emp_no=emp_no).first()
    if user:
        return user
    user = User(emp_no=emp_no, name=name, department=department, email=email,
                password_hash=generate_password_hash(password), must_change_pw=must_change)
    user.roles = [UserRole(role=r) for r in roles]
    db.session.add(user)
    db.session.commit()
    return user


def seed_all(demo=False):
    seed_rules(2026)
    if demo and DEMO_FILE.exists():
        for u in json.loads(DEMO_FILE.read_text(encoding="utf-8")):
            create_user(u["emp_no"], u["name"], u["password"], u["roles"], u.get("department", ""),
                        must_change=False)
