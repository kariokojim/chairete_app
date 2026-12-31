from decimal import Decimal
from datetime import datetime, timedelta

from sacco_app.extensions import db
from sacco_app.models.member import Member, SaccoAccount
from sacco_app.models.loan import Loan


# ==========================================================
# ACTIVE SAVINGS MEMBERS
# ==========================================================

def get_active_savings_members():

    cutoff_date = datetime.utcnow() - timedelta(days=60)

    return (
        db.session.query(Member)
        .join(
            SaccoAccount,
            Member.member_no == SaccoAccount.member_no
        )
        .filter(
            SaccoAccount.account_type == "SAVINGS",
            SaccoAccount.status == "active",
            SaccoAccount.balance > Decimal("0.00"),
            SaccoAccount.updated_at >= cutoff_date,
            Member.phone.isnot(None),
            Member.phone != ""
        )
        .distinct()
        .all()
    )


# ==========================================================
# ACTIVE LOAN MEMBERS
# ==========================================================

def get_active_loan_members():

    return (
        db.session.query(Member)
        .join(
            Loan,
            Member.member_no == Loan.member_no
        )
        .filter(
            Loan.status == "Active",
            Loan.balance > Decimal("0.00"),
            Member.phone.isnot(None),
            Member.phone != ""
        )
        .distinct()
        .all()
    )


# ==========================================================
# BULK MEMBER BALANCES
# ==========================================================

def get_member_balances_bulk(member_nos):

    if not member_nos:
        return {}

    accounts = (
        SaccoAccount.query
        .filter(
            SaccoAccount.member_no.in_(member_nos),
            SaccoAccount.account_type.in_([
                "SAVINGS",
                "LOAN",
                "INTEREST"
            ])
        )
        .all()
    )

    balances = {}

    for account in accounts:

        member_no = account.member_no

        if member_no not in balances:
            balances[member_no] = {
                "savings": Decimal("0.00"),
                "loan": Decimal("0.00"),
                "interest": Decimal("0.00")
            }

        balance = account.balance or Decimal("0.00")

        if account.account_type == "SAVINGS":
            balances[member_no]["savings"] = balance

        elif account.account_type == "LOAN":
            balances[member_no]["loan"] = balance

        elif account.account_type == "INTEREST":
            balances[member_no]["interest"] = balance

    return balances


# ==========================================================
# SAVINGS SMS
# ==========================================================

def build_savings_message(template, member, balances=None):

    if balances is not None:

        data = balances.get(
            member.member_no,
            {
                "savings": Decimal("0.00"),
                "loan": Decimal("0.00"),
                "interest": Decimal("0.00")
            }
        )

        savings = data["savings"]

    else:

        balances = get_member_balances_bulk(
            [member.member_no]
        )

        data = balances.get(
            member.member_no,
            {
                "savings": Decimal("0.00"),
                "loan": Decimal("0.00"),
                "interest": Decimal("0.00")
            }
        )

        savings = data["savings"]

    message = template

    message = message.replace(
        "{MEMBER_NO}",
        member.member_no
    )

    message = message.replace(
        "{NAME}",
        member.name or ""
    )

    message = message.replace(
        "{SAVINGS}",
        f"{savings:,.2f}"
    )

    return message.strip()


# ==========================================================
# LOAN SMS
# ==========================================================

def build_loan_message(template, member, balances=None):

    if balances is not None:

        data = balances.get(
            member.member_no,
            {
                "savings": Decimal("0.00"),
                "loan": Decimal("0.00"),
                "interest": Decimal("0.00")
            }
        )

        loan = data["loan"]
        interest = data["interest"]

    else:

        balances = get_member_balances_bulk(
            [member.member_no]
        )

        data = balances.get(
            member.member_no,
            {
                "savings": Decimal("0.00"),
                "loan": Decimal("0.00"),
                "interest": Decimal("0.00")
            }
        )

        loan = data["loan"]
        interest = data["interest"]

    message = template

    message = message.replace(
        "{MEMBER_NO}",
        member.member_no
    )

    message = message.replace(
        "{NAME}",
        member.name or ""
    )

    message = message.replace(
        "{LOAN}",
        f"{loan:,.2f}"
    )

    message = message.replace(
        "{INTEREST}",
        f"{interest:,.2f}"
    )

    return message.strip()