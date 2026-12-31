from flask import (
    Blueprint,
    render_template,
    flash,
    redirect,
    url_for,
    request
)

from flask_login import login_required, current_user

from datetime import datetime
import uuid

from sacco_app.extensions import db

from sacco_app.utils.sms import send_sms

from sacco_app.models.sms import SMSBatch, SMSHistory

from .forms import BalanceSMSForm

from .services import (
    get_active_savings_members,
    get_active_loan_members,
    get_member_balances_bulk,
    build_savings_message,
    build_loan_message,
)


communication_bp = Blueprint(
    "communication",
    __name__,
    template_folder="templates"
)

# ==========================================================
# DEFAULT SMS TEMPLATES
# ==========================================================
from datetime import date, timedelta

today = date.today()

# Last day of the previous month
last_day_previous_month = today.replace(day=1) - timedelta(days=1)

# Add ordinal suffix: 1st, 2nd, 3rd, 4th, etc.
day = last_day_previous_month.day

if 10 < day % 100 < 14:
    suffix = "th"
else:
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")

date_text = f"{day}{suffix} {last_day_previous_month.strftime('%b')}"

SAVINGS_TEMPLATE = (
    "Dear Member {MEMBER_NO}, Your SACCO Savings as at "
    f"{date_text} is KES {{SAVINGS}}. "
    "Deposit via Paybill 400222, Account: 412673#{MEMBER_NO}. "
    "From PCEA Chairete SACCO"
)

LOAN_TEMPLATE = (
    "Dear Member {MEMBER_NO}, Remember to pay your monthly loan by every Last Day of the Month. "
    f"Your Loan Balance as at {date_text} is KES {{LOAN}}. "
    "Deposit via Paybill 400222, Account: 412673#{MEMBER_NO}. "
    "From PCEA Chairete SACCO"
)


# ==========================================================
# SEND BALANCE SMS
# ==========================================================

@communication_bp.route("/send-balance", methods=["GET", "POST"])
@login_required
def send_balance():

    form = BalanceSMSForm()

    preview = []

    total_members = 0
    recipients = 0
    missing_phone = 0
    estimated_sms = 0
    estimated_cost = 0

    # --------------------------------------------------
    # DEFAULT MESSAGE
    # --------------------------------------------------

    if not form.message.data:

        if form.template.data == "LOAN":
            form.message.data = LOAN_TEMPLATE
        else:
            form.message.data = SAVINGS_TEMPLATE

    # --------------------------------------------------
    # POST
    # --------------------------------------------------

    if request.method == "POST":

        action = request.form.get("action")

        # Make sure form is valid
        if not form.validate():

            flash(
                "Please check the form and try again.",
                "danger"
            )

        else:

            sms_type = form.template.data

            # ------------------------------------------
            # GET MEMBERS
            # ------------------------------------------

            if sms_type == "LOAN":

                members = get_active_loan_members()

            else:

                members = get_active_savings_members()

            total_members = len(members)

            # ------------------------------------------
            # GET BALANCES
            # ------------------------------------------

            member_nos = [
                member.member_no
                for member in members
            ]

            balances = get_member_balances_bulk(
                member_nos
            )

            # ------------------------------------------
            # BUILD SMS
            # ------------------------------------------

            for member in members:

                if not member.phone:

                    missing_phone += 1
                    continue

                if sms_type == "LOAN":

                    message = build_loan_message(
                        form.message.data,
                        member,
                        balances
                    )

                else:

                    message = build_savings_message(
                        form.message.data,
                        member,
                        balances
                    )

                preview.append({
                    "member_no": member.member_no,
                    "name": member.name,
                    "phone": member.phone,
                    "message": message
                })

            # ------------------------------------------
            # COUNTS
            # ------------------------------------------

            recipients = len(preview)

            estimated_sms = recipients

            estimated_cost = estimated_sms * 2

            # ------------------------------------------
            # PREVIEW
            # ------------------------------------------

            if action == "preview":

                return render_template(
                    "communication/send_balance_sms.html",

                    form=form,

                    preview=preview[:10],

                    total_members=total_members,

                    recipients=recipients,

                    missing_phone=missing_phone,

                    estimated_sms=estimated_sms,

                    estimated_cost=estimated_cost
                )

    # --------------------------------------------------
    # PAGE
    # --------------------------------------------------

    return render_template(
        "communication/send_balance_sms.html",

        form=form,

        preview=preview[:5],

        total_members=total_members,

        recipients=recipients,

        missing_phone=missing_phone,

        estimated_sms=estimated_sms,

        estimated_cost=estimated_cost
    )