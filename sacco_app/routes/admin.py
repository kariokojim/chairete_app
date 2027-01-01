from sacco_app.utils.audit import log_activity
from flask import Blueprint, render_template, redirect, url_for, flash, request,jsonify,send_file, current_app
from flask_login import login_required,current_user
from datetime import datetime, timedelta
from sacco_app.extensions import db,csrf
from sacco_app.models import CreditCommitteeMember,User,Member,generate_account_number,SaccoAccount,Transaction, Loan,LoanGuarantor, LoanSchedule, LoanInterest,AuditLog,CreditCommitteeApproval,LoanApplication
from sacco_app.forms import MemberStatementForm,CommitteeMemberForm,LoanApplicationForm,UserForm,AddMemberForm,LoanRepaymentForm,OpenAccountForm,PaymentPostingForm,LoanDisbursementForm,GuarantorForm,MemberDepositSearchForm
from werkzeug.security import generate_password_hash
from sacco_app.utils.transactions import post_savings
from decimal import Decimal
from io import BytesIO
from flask import make_response, request
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib import colors
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet
import random, uuid
import pandas as pd
from werkzeug.utils import secure_filename
import os
from flask_mail import Message
from datetime import datetime
from flask import current_app
from sqlalchemy import text   
from sacco_app.models import NextOfKin, Beneficiary
from sacco_app.utils.receipt_utils import generate_receipt_no
from sacco_app.utils.loan_email_utils import send_loan_schedule_email
from sacco_app.utils.async_tasks import run_async
from sacco_app.utils.receipt_tasks import send_receipt_background
from sacco_app.utils.sms import send_sms
from sacco_app.models.sms import SMSBatch, SMSHistory




def role_required_admin():
    return current_user.is_authenticated and current_user.role == 'admin'


admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


# List Users
@admin_bp.route('/users/list', methods=['GET'])
@login_required
def list_users():
    if current_user.role != 'admin':
        flash("You are not authorized to view user management.", "danger")
        return redirect(request.referrer or url_for('admin.dashboard'))

    users = User.query.order_by(User.created_at.desc()).all()
    return render_template('admin/list_users.html', users=users)


# Create User (GET: show form, POST: create user)
@admin_bp.route('/users/create', methods=['GET', 'POST'])
@login_required
def create_user():
    if current_user.role != 'admin':
        flash("You are not authorized to Create a new user.", "danger")
        return redirect(request.referrer or url_for('admin.dashboard'))
    form = UserForm()

    if form.validate_on_submit():
        username = form.username.data.strip()
        email = form.email.data.strip()
        password = form.password.data.strip()
        role = form.role.data

        # extra backend validation
        if not username or not email or not password:
            flash("All fields are required.", "danger")
            return redirect(url_for('admin.create_user'))

        # create the user
        user = User(username=username, email=email, role=role)
        user.set_password(password)

        db.session.add(user)
        db.session.commit()

        flash("User created successfully!", "success")
        return redirect(url_for('admin.list_users'))  # redirect anywhere you want

    # Render the form if GET or validation failed
    return render_template("admin/create_user.html", form=form)


#### creat user on mobile 

from flask import request, jsonify
from flask_cors import CORS

@admin_bp.route('/api/users/create', methods=['POST'])
def api_create_user():
    data = request.json

    username = data.get('username', '').strip()
    email = data.get('email', '').strip()
    password = data.get('password', '').strip()
    role = data.get('role', 'member')

    if not username or not email or not password:
        return jsonify({
            "status": "error",
            "message": "All fields are required"
        }), 400

    # check if user exists
    existing = User.query.filter_by(email=email).first()
    if existing:
        return jsonify({
            "status": "error",
            "message": "User already exists"
        }), 400

    user = User(username=username, email=email, role=role)
    user.set_password(password)

    db.session.add(user)
    db.session.commit()

    return jsonify({
        "status": "success",
        "message": "User created successfully"
    })
    
    
## mobile login api page;

from werkzeug.security import check_password_hash
from flask_jwt_extended import create_access_token

@admin_bp.route('/api/login', methods=['POST'])
def api_login():

    data = request.json

    username = data.get('username', '').strip()
    password = data.get('password', '').strip()

    if not username or not password:
        return jsonify({
            "status": "error",
            "message": "Username and password required"
        }), 400

    user = User.query.filter_by(username=username).first()

    if not user:
        return jsonify({
            "status": "error",
            "message": "User not found"
        }), 404

    if not user.check_password(password):
        return jsonify({
            "status": "error",
            "message": "Invalid password"
        }), 401   
    access_token = create_access_token(
        identity=user.username)


    return jsonify({
        "status": "success",
        "token": access_token,
        "message": "Login successful",
        "username": user.username,
        "role": user.role
    })
    
    
### Mobile api get balances
@admin_bp.route('/api/dashboard/<username>', methods=['GET'])
def api_dashboard(username):

    user = User.query.filter_by(username=username).first()

    if not user:
        return jsonify({
            "status": "error",
            "message": "User not found"
        }), 404

    accounts = SaccoAccount.query.filter_by(
        member_no=username
    ).all()

    savings_balance = 0
    share_capital = 0
    loan_balance = 0

    for account in accounts:

        if account.account_type == "SAVINGS":
            savings_balance = float(account.balance)

        elif account.account_type == "SHARE_CAPITAL":
            share_capital = float(account.balance)

        elif account.account_type == "LOAN":
            loan_balance = float(account.balance)

    return jsonify({

        "status": "success",

        "username": username,

        "savings_balance": savings_balance,

        "share_capital": share_capital,

        "loan_balance": loan_balance,
    })
##generate or add new member
def generate_member_no():
    # Get last member
    last_member = Member.query.order_by(Member.member_no.desc()).first()
    if not last_member or not last_member.member_no:
        return "M0001"
    # Extract numeric part and increment
    last_no = int(last_member.member_no[1:])  # Remove the 'M'
    next_no = last_no + 1
    return f"M{next_no:04d}"
# Add New Member
# ==========================================================
# NEW MEMBER WELCOME SMS
# ==========================================================

WELCOME_MEMBER_SMS = """Dear {NAME}, Welcome to PCEA Chairete SACCO. Your Member No is {MEMBER_NO}.
Deposit via Paybill 400222, Account: 412673#{MEMBER_NO}
Thank you."""
@admin_bp.route(
    '/members/add',
    methods=['GET', 'POST'],
    endpoint='add_member'
)
@login_required
def add_member_view():
    if not role_required_admin():
        flash(
            "You are not authorized!",
            "danger"
        )
        return redirect(
            url_for('admin.dashboard')
        )

    form = AddMemberForm()

    if form.validate_on_submit():

        # =====================================================
        # GENERATE MEMBER NUMBER
        # =====================================================

        member_no = generate_member_no()

        # =====================================================
        # CREATE MEMBER
        # =====================================================

        new_member = Member(
            member_no=member_no,
            name=form.name.data,
            email=form.email.data,
            phone=form.phone.data,
            dob=form.dob.data,
            id_no=form.id_no.data,
            congregation=form.congregation.data,
            gender=form.gender.data,
            created_by=current_user.id
        )

        db.session.add(new_member)

        # =====================================================
        # SAVE MEMBER
        # =====================================================

        try:

            db.session.commit()

        except Exception as e:

            db.session.rollback()

            flash(
                f"Unable to register member: {str(e)}",
                "danger"
            )

            return render_template(
                "admin/add_member.html",
                form=form
            )

        # =====================================================
        # SEND WELCOME SMS
        # =====================================================

        sms_sent = False

        if new_member.phone:

            welcome_message = WELCOME_MEMBER_SMS.replace(
                "{MEMBER_NO}",
                new_member.member_no
            )

            welcome_message = welcome_message.replace(
                "{NAME}",
                new_member.name or ""
            )

            try:

                result = send_sms(
                    new_member.phone,
                    welcome_message
                )

                sms_sent = result.get("success", False)

                # =================================================
                # CREATE SMS HISTORY
                # =================================================

                batch_no = (
                    "WELCOME-"
                    + datetime.utcnow().strftime(
                        "%Y%m%d%H%M%S"
                    )
                    + "-"
                    + uuid.uuid4().hex[:6].upper()
                )

                batch = SMSBatch(
                    batch_no=batch_no,
                    sms_type="WELCOME",
                    total_recipients=1,
                    sent_count=1 if sms_sent else 0,
                    failed_count=0 if sms_sent else 1,
                    status=(
                        "COMPLETED"
                        if sms_sent
                        else "COMPLETED_WITH_ERRORS"
                    ),
                    created_by=str(
                        getattr(
                            current_user,
                            "username",
                            current_user.id
                        )
                    ),
                    completed_at=datetime.utcnow()
                )

                db.session.add(batch)

                db.session.flush()

                history = SMSHistory(
                    batch_id=batch.id,
                    member_no=new_member.member_no,
                    phone=new_member.phone,
                    message=welcome_message,
                    sms_type="WELCOME",
                    status="SENT" if sms_sent else "FAILED",
                    provider_response=result.get(
                        "response"
                    ),
                    sent_at=(
                        datetime.utcnow()
                        if sms_sent
                        else None
                    )
                )

                db.session.add(history)

                db.session.commit()

            except Exception as e:

                # SMS failure should NOT affect
                # the already-created member.

                db.session.rollback()

                sms_sent = False

                current_app.logger.exception(
                    "Welcome SMS failed for member %s",
                    new_member.member_no
                )

        # =====================================================
        # USER MESSAGE
        # =====================================================

        if sms_sent:

            flash(
                f"Member {new_member.member_no} "
                f"added successfully and welcome SMS sent.",
                "success"
            )

        elif not new_member.phone:

            flash(
                f"Member {new_member.member_no} "
                f"added successfully, but no phone number "
                f"was provided.",
                "warning"
            )

        else:

            flash(
                f"Member {new_member.member_no} "
                f"added successfully, but the welcome SMS "
                f"could not be sent.",
                "warning"
            )

        return redirect(
            url_for('admin.list_members')
        )

    return render_template(
        "admin/add_member.html",
        form=form
    )
# List Members 
@admin_bp.route('/members/list')
@login_required
def list_members():

    if current_user.role != 'admin':
        flash('Access denied', 'danger')
        return redirect(url_for('admin.dashboard'))

    # --------------------------------------------------
    # Pagination
    # --------------------------------------------------

    page = request.args.get(
        'page',
        1,
        type=int
    )

    members = (
        Member.query
        .with_entities(
            Member.id,
            Member.member_no,
            Member.name,
            Member.phone,
            Member.congregation
        )
        .order_by(
            Member.id.desc()
        )
        .paginate(
            page=page,
            per_page=10,
            error_out=False
        )
    )

    # --------------------------------------------------
    # AJAX request
    # --------------------------------------------------

    if request.headers.get(
        'X-Requested-With'
    ) == 'XMLHttpRequest':

        return render_template(
            'admin/_member_table.html',
            members=members
        )

    # --------------------------------------------------
    # Normal page
    # --------------------------------------------------

    return render_template(
        'admin/list_members.html',
        members=members
    )
    
@admin_bp.route('/members/account/open', methods=['GET', 'POST'])
@login_required
def open_account():
    form = OpenAccountForm()
    if form.validate_on_submit():
        member_no = form.member_no.data.strip()
        account_type = form.account_type.data

        member = Member.query.filter_by(member_no=member_no).first()
        if not member:
            flash("Member not found.", "danger")
            return redirect(url_for('admin.open_account'))

        account_number = generate_account_number(member_no, account_type)
        new_account = SaccoAccount(
            member_no=member_no,
            account_number=account_number,
            account_type=account_type,
            created_by=current_user.username
        )

        db.session.add(new_account)
        db.session.commit()

        flash(f"{account_type} account opened successfully with account number {account_number}", "success")
        return redirect(url_for('admin.open_account'))

    return render_template('admin/open_account.html', form=form)
@admin_bp.route('/get_member_name', methods=['GET'])
@login_required
def get_member_name():
    member_no = request.args.get('member_no')
    member = Member.query.filter_by(member_no=member_no).first()
    if member:
        return jsonify({'name': member.name})
    else:
        return jsonify({'name': ''})
# Route to DISPLAY the form

# Route to display the deposit form
@admin_bp.route('/transactions/post', methods=['GET'])
@login_required
def post_transaction():
    from sacco_app.forms import PaymentPostingForm
    form = PaymentPostingForm()
    return render_template('admin/post_transaction.html', form=form)


# Route to handle deposit posting (savings)
@admin_bp.route('/transactions/post/savings', methods=['POST'])
@login_required
def post_savings_transaction():
    try:
        member_no = request.form.get('member_no')
        amount = Decimal(request.form.get('amount', '0'))
        narration = request.form.get('narration')
        bank_txn_date = request.form.get('bank_txn_date')

        if not (member_no and amount > 0):
            flash("Invalid member or amount.", "danger")
            return redirect(url_for('admin.post_transaction'))

        member = Member.query.filter_by(member_no=member_no).first()
        if not member:
            flash(f"Member {member_no} not found.", "danger")
            return redirect(url_for('admin.post_transaction'))

        txn_date = datetime.strptime(bank_txn_date, '%Y-%m-%d') if bank_txn_date else datetime.now()

        # 1️⃣ Member’s savings account
        member_savings_acc = SaccoAccount.query.filter_by(
            member_no=member_no, account_type='SAVINGS'
        ).with_for_update().first()
        if not member_savings_acc:
            flash("Member does not have a savings account.", "danger")
            return redirect(url_for('admin.post_transaction'))

        # 2️⃣ Cash control account (M000GL_CASH)
        cash_acc = SaccoAccount.query.filter_by(account_number='M000GL_CASH').with_for_update().first()
        account_no_cash_acc=cash_acc.account_number,

        # 3️⃣ Savings control account (M000GL_SAVINGS)
        savings_ctrl_acc = SaccoAccount.query.filter_by(account_number='M000GL_SAVINGS').with_for_update().first()

        if not (cash_acc and savings_ctrl_acc):
            flash("Cash or savings control account missing.", "danger")
            return redirect(url_for('admin.post_transaction'))

        txn_no = f"TXN{uuid.uuid4().hex[:10].upper()}"  # e.g. TXN4A6F9B7C2E

        # ---------- TRANSACTION LOGIC ----------
        # Debit: Cash (money received)
        # Credit: Member Savings
        # Credit: Savings Control (liability increase)
        transactions = []

        # Debit Cash Account
        cash_acc.balance += amount
        cash_acc_running_balance=cash_acc.balance
        txn1 = Transaction(
            txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
            member_no=member_no,
            account_no=account_no_cash_acc,
            gl_account='CASH_ACC',
            tran_type='ASSET',
            debit_amount=amount,
            reference=txn_no,
            credit_amount=Decimal('0'),
            narration=f"Deposit by {member_no} - {narration}",
            bank_txn_date=txn_date,
            posted_by=current_user.username,
            running_balance=cash_acc_running_balance
        )
        transactions.append(txn1)

        # Credit Member Savings Account
        member_savings_acc.balance += amount
        txn2 = Transaction(
            txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
            member_no=member_no,
            account_no=member_savings_acc.account_number,
            gl_account='SAVINGS',
            tran_type='SAVINGS',
            debit_amount=Decimal('0'),
            reference=txn_no,
            credit_amount=amount,
            narration=f"Deposit to Savings ({member_no})",
            bank_txn_date=txn_date,
            posted_by=current_user.username,
            running_balance=member_savings_acc.balance,
            created_at=datetime.now()
        )
        transactions.append(txn2)
        txn_no3 = f"TXN{uuid.uuid4().hex[:10].upper()}"
        # Credit Savings Control Account
        savings_ctrl_acc.balance += amount
        txn3 = Transaction(
            txn_no=txn_no3,
            member_no='M000GL',
            account_no=savings_ctrl_acc.account_number,
            gl_account='SAVINGS_CONTROL',
            tran_type='LIABILITY',
            debit_amount=Decimal('0'),
            reference=txn_no,
            credit_amount=amount,
            narration=f"Savings control posting for {member_no}",
            bank_txn_date=txn_date,
            posted_by=current_user.username,
            running_balance=savings_ctrl_acc.balance,
            created_at=datetime.now()
        )
        transactions.append(txn3)

        # ---------- COMMIT ----------
        for t in transactions:
            db.session.add(t)
        db.session.commit()

        flash(f"✅ KES {amount:,.2f} successfully posted to {member_no}", "success")

        # -------------------------------------------------
        # 1️⃣ Find the MEMBER savings credit transaction
        # -------------------------------------------------
        member_txn = None
        for t in transactions:
            if t.account_no == member_savings_acc.account_number and t.credit_amount > 0:
                member_txn = t
                break

        if not member_txn:
            flash("Deposit posted but receipt could not be generated.", "warning")
            return redirect(url_for('admin.list_member_deposits'))

        # -------------------------------------------------
        # 2️⃣ Fetch member
        # -------------------------------------------------
        member = Member.query.filter_by(member_no=member_txn.member_no).first()

        # -------------------------------------------------
        # 3️⃣ Queue receipt + email in background
        # -------------------------------------------------
        if member and member.email:
            receipt_no = generate_receipt_no()

            run_async(
                current_app._get_current_object(),
                send_receipt_background,
                member,
                member_txn,
                receipt_no
            )

        else:
            flash("Deposit posted but member has no email for receipt.", "warning")


    except Exception as e:
        db.session.rollback()
        flash(f"Error posting deposit: {str(e)}", "danger")

    return redirect(url_for('admin.post_transaction'))
    
 #list member deposits

@admin_bp.route('/member-deposits', methods=['GET', 'POST'])
@login_required
def list_member_deposits():
    form = MemberDepositSearchForm()
    deposits = []
    member = None

    if request.method == 'POST' and form.validate_on_submit():
        member_no = form.member_no.data.strip()
        start_date = form.start_date.data
        end_date = form.end_date.data

        # Fetch member
        member = Member.query.filter_by(member_no=member_no).first()

        if not member:
            flash(f"Member {member_no} not found.", "danger")
            # ✅ Re-render the same page (not redirect) to avoid loop
            return render_template('admin/list_member_deposits.html',form=form,deposits=[],member= None)

        # ✅ Query only member savings transactions
        deposits = Transaction.query.filter(
            Transaction.member_no == member_no,
            Transaction.bank_txn_date.between(start_date, end_date),
            Transaction.tran_type.in_(['SAVINGS', 'LIABILITY'])
        ).order_by(Transaction.id.asc()).all()

        return render_template(
            'admin/list_member_deposits.html',
            form=form,
            deposits=deposits,
            member=member
        )

    # Default GET request — show empty form
    return render_template(
        'admin/list_member_deposits.html',
        form=form,
        deposits=[],
        member=None
    )
    
    # display name on form
from flask import jsonify

@admin_bp.route('/api/member_info/<member_no>')
@login_required
def api_member_info(member_no):
    """Return basic member info and savings balance for AJAX."""
    member = Member.query.filter_by(member_no=member_no).first()
    if not member:
        return jsonify({'error': 'Member not found'}), 404

    savings_acc = SaccoAccount.query.filter_by(member_no=member_no, account_type='SAVINGS').first()
    savings_balance = float(savings_acc.balance) if savings_acc else 0.00

    return jsonify({
        'member_no': member.member_no,
        'member_name': member.name,
        'savings_balance': savings_balance
    })



    
    #LOAN DISBURSMENT
def generate_schedule_pdf(loan, schedules, member):
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4)
    styles = getSampleStyleSheet()
    elements = []

    elements.append(Paragraph("<b>Loan Repayment Schedule</b>", styles['Title']))
    elements.append(Spacer(1, 12))

    elements.append(Paragraph(f"Member: {member.name}", styles['Normal']))
    elements.append(Paragraph(f"Loan No: {loan.loan_no}", styles['Normal']))
    elements.append(Paragraph(f"Loan Amount: {loan.loan_amount:,.2f}", styles['Normal']))
    elements.append(Spacer(1, 12))

    data = [["Inst#", "Due Date", "Principal", "Interest", "Premium", "Total", "Balance"]]

    for s in schedules:
        premium = getattr(s, "premium_due", Decimal("0.00"))
        total_due = (s.principal_due + s.interest_due + premium).quantize(Decimal("0.01"))

        data.append([
            s.installment_no,
            s.due_date.strftime("%d-%b-%Y"),
            f"{s.principal_due:,.2f}",
            f"{s.interest_due:,.2f}",
            f"{premium:,.2f}",
            f"{total_due:,.2f}",
            f"{s.principal_balance:,.2f}",
        ])

    table = Table(data)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
    ]))

    elements.append(table)
    doc.build(elements)

    buffer.seek(0)
    return buffer


"""Loan disbursement route – creates loan, GL entries, guarantors, and schedules."""
from flask import render_template, request, flash, redirect, url_for, send_file, current_app
from flask_login import login_required, current_user
from decimal import Decimal
from datetime import datetime
from dateutil.relativedelta import relativedelta
import uuid, re
from io import BytesIO

from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet

from sacco_app.models import (
    Member, Loan, LoanGuarantor, LoanSchedule,
    SaccoAccount, Transaction
)

@admin_bp.route('/loans/disburse', methods=['GET', 'POST'])
@login_required
def disburse_loan():

    form = LoanDisbursementForm()

    # ---------------- GUARANTOR PARSER ----------------
    def parse_guarantors(formdata):
        idxs = set()
        pattern = re.compile(r"^guarantors\[(\d+)\]\[(member_no|amount_guaranteed)\]$")

        for k in formdata.keys():
            m = pattern.match(k)
            if m:
                idxs.add(int(m.group(1)))

        parsed = []
        for i in sorted(list(idxs)):
            gno = (formdata.get(f"guarantors[{i}][member_no]") or "").strip()
            gamt = formdata.get(f"guarantors[{i}][amount_guaranteed]") or "0"

            if gno:
                try:
                    parsed.append({
                        "member_no": gno,
                        "amount_guaranteed": Decimal(str(gamt))
                    })
                except:
                    parsed.append({
                        "member_no": gno,
                        "amount_guaranteed": Decimal("0.00")
                    })

        return parsed

    # ---------------- FORM VALIDATION ----------------
    if request.method == 'POST' and not form.validate_on_submit():
        flash(f"Form validation failed: {form.errors}", "warning")
        return render_template('admin/disburse_loan.html', form=form)

    if form.validate_on_submit():
        try:
            # ---------------- INPUTS ----------------
            member_no = form.member_no.data.strip()
            loan_amount = Decimal(str(form.loan_amount.data)).quantize(Decimal('0.01'))
            loan_period = int(form.loan_period.data)
            loan_type = (getattr(form, 'loan_type', None).data or 'normal').lower().strip()
            guarantors = parse_guarantors(request.form)
            # ---------------- GUARANTOR VALIDATION ----------------
            if not guarantors:
                flash("At least one guarantor is required.", "danger")
                return render_template('admin/disburse_loan.html', form=form)

            total_guaranteed = sum(
                g["amount_guaranteed"] for g in guarantors
            )

            if total_guaranteed < loan_amount:
                flash(
                    f"Loan is not fully guaranteed. "
                    f"Guaranteed: {total_guaranteed:,.2f} "
                    f"Required: {loan_amount:,.2f}",
                    "danger"
                )
                return render_template('admin/disburse_loan.html', form=form)
            guarantor_numbers = [g["member_no"] for g in guarantors]

            if len(guarantor_numbers) != len(set(guarantor_numbers)):
                flash("A guarantor has been selected more than once.", "danger")
                return render_template('admin/disburse_loan.html', form=form)
            # ---------------- GUARANTOR SAVINGS VALIDATION ----------------
            for g in guarantors:

                guarantor_savings = SaccoAccount.query.filter_by(
                    member_no=g["member_no"],
                    account_type="SAVINGS"
                ).first()

                savings_balance = (
                    guarantor_savings.balance
                    if guarantor_savings
                    else Decimal("0.00")
                )

                if g["amount_guaranteed"] > savings_balance:
                    flash(
                        f"Guarantor {g['member_no']} cannot guarantee "
                        f"{g['amount_guaranteed']:,.2f}. "
                        f"Available savings: {savings_balance:,.2f}.",
                        "danger"
                    )
                    return render_template(
                        "admin/disburse_loan.html",
                        form=form
                    )
            # ---------------- CONSTANTS ----------------
            PROCESSING_FEE_RATE = Decimal('0.005')   # 0.5%
            INSURANCE_RATE = Decimal('0.015')        # 1.5%
            ANNUAL_RATE = Decimal('15.0')

            monthly_rate = (ANNUAL_RATE / Decimal('100')) / Decimal('12')

            processing_fee = (loan_amount * PROCESSING_FEE_RATE).quantize(Decimal('0.01'))
            insurance_total = (loan_amount * INSURANCE_RATE).quantize(Decimal('0.01'))
            monthly_premium = (insurance_total / loan_period).quantize(Decimal('0.01'))

            net_disbursed = (loan_amount - processing_fee).quantize(Decimal('0.01'))

            # ---------------- MEMBER VALIDATION ----------------
            member = Member.query.filter_by(member_no=member_no).first()
            if not member:
                flash("Member not found.", "danger")
                return render_template('admin/disburse_loan.html', form=form)

            savings_acc = SaccoAccount.query.filter_by(
                member_no=member_no,
                account_type='SAVINGS'
            ).first()

            if not savings_acc or savings_acc.balance <= 0:
                flash("Member has insufficient savings.", "danger")
                return render_template('admin/disburse_loan.html', form=form)

            if loan_amount > (savings_acc.balance * 3):
                flash("Loan exceeds 3× savings.", "danger")
                return render_template('admin/disburse_loan.html', form=form)

            # ---------------- ACTIVE LOAN CHECK ----------------
            active_loan = Loan.query.filter(
                Loan.member_no == member_no,
                Loan.status.in_(["Active", "Disbursed"]),
                Loan.balance > 0
            ).first()
            
            # ---------------- TOP-UP DEFAULTS ----------------
            settlement_amount = Decimal("0.00")
            interest_due = Decimal("0.00")
                        

            if loan_type != 'topup' and active_loan:
                flash("Member already has an active loan.", "danger")
                return render_template('admin/disburse_loan.html', form=form)
            if loan_type == 'topup':

                if not active_loan:
                    flash("No active loan to top-up.", "danger")
                    return render_template('admin/disburse_loan.html', form=form)

                settlement_amount = active_loan.balance

                interest_due = LoanSchedule.query.filter(
                    LoanSchedule.loan_no == active_loan.loan_no,
                    LoanSchedule.status == "DUE"
                ).with_entities(
                    db.func.sum(
                        LoanSchedule.interest_due - LoanSchedule.interest_paid
                    )
                ).scalar() or Decimal("0.00")

                settlement_amount += Decimal(str(interest_due))

                if loan_amount <= settlement_amount:
                    flash("Top-up amount must exceed outstanding balance.", "danger")
                    return render_template('admin/disburse_loan.html', form=form)
            if loan_type == "topup":
                net_disbursed = (
                    loan_amount-settlement_amount-processing_fee).quantize(Decimal("0.01"))
            else:
                net_disbursed = (loan_amount- processing_fee).quantize(Decimal("0.01"))

            # ---------------- GL ACCOUNTS ----------------
            gl_cash = SaccoAccount.query.filter_by(account_number='M000GL_CASH').first()
            gl_loan_control = SaccoAccount.query.filter_by(account_number='M000GL_LOAN').first()
            gl_fee_income = SaccoAccount.query.filter_by(account_number='M000GL_REG_FEE').first()

            if not all([gl_cash, gl_loan_control, gl_fee_income]):
                flash("Missing GL accounts.", "danger")
                return render_template('admin/disburse_loan.html', form=form)

            # ---------------- MEMBER LOAN ACCOUNTS ----------------
            loan_acct_no = f"{member_no}_LOAN"
            int_acct_no = f"{member_no}_INTEREST"

            loan_acct = SaccoAccount.query.filter_by(account_number=loan_acct_no).first()
            if not loan_acct:
                loan_acct = SaccoAccount(
                    member_no=member_no,
                    account_number=loan_acct_no,
                    account_type='LOAN',
                    created_by=current_user.username,
                    balance=Decimal('0.00')
                )
                db.session.add(loan_acct)

            int_acct = SaccoAccount.query.filter_by(account_number=int_acct_no).first()
            if not int_acct:
                int_acct = SaccoAccount(
                    member_no=member_no,
                    account_number=int_acct_no,
                    account_type='INTEREST',
                    created_by=current_user.username,
                    balance=Decimal('0.00')
                )
                db.session.add(int_acct)

            db.session.flush()

            # ---------------- LOAN NUMBER ----------------
            last_loan = Loan.query.order_by(Loan.id.desc()).first()
            loan_no = f"LN{(last_loan.id + 1) if last_loan else 1:04d}"

            # ---------------- CREATE LOAN ----------------
            new_loan = Loan(
            loan_no=loan_no,
            member_no=member_no,
            loan_account=loan_acct_no,
            interest_account=int_acct_no,
            loan_amount=loan_amount,
            is_topup=(loan_type == "topup"),      
            topup_from_loan=active_loan.loan_no if active_loan else None, 
            settlement_amount=settlement_amount if loan_type=="topup" else Decimal("0.00"),
            net_disbursed=net_disbursed,
            loan_period=loan_period,
            balance=loan_amount,
            interest_rate=ANNUAL_RATE,
            status='Active',
            disbursed_by=current_user.id,
            created_at=datetime.now(),
            disbursed_date=datetime.now().date(),
            loan_type=loan_type        )

            db.session.add(new_loan)
            db.session.flush()      # <-- new loan now exists in DB session
            import uuid

            txn_no = f"TXN{uuid.uuid4().hex[:10].upper()}"
            today = datetime.now()

            # -----------------------------------------------------
            # Debit Member Loan Account
            # -----------------------------------------------------
            loan_txn = Transaction(
                txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
                member_no=member_no,
                account_no=loan_acct_no,
                gl_account="MEMBER_LOAN",
                debit_amount=Decimal("0.00"),
                credit_amount=loan_amount,
                running_balance=loan_amount,
                reference=txn_no,
                narration=f"Loan disbursement - {loan_no}",
                bank_txn_date=today,
                tran_type="LOAN_DISBURSEMENT",
                posted_by=current_user.username,
                created_at=today
            )

            db.session.add(loan_txn)

            # -----------------------------------------------------
            # Credit Cash GL
            # -----------------------------------------------------
            gl_loan_txn = Transaction(
                txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
                member_no="M000GL",
                account_no="M000GL_LOAN",
                gl_account="LOAN_CONTROL",
                debit_amount=loan_amount,
                credit_amount=Decimal("0.00"),
                running_balance=gl_loan_control.balance +loan_amount,
                reference=txn_no,
                narration=f"LOAN_CONTROL disbursement-{member_no}-{loan_no}",
                bank_txn_date=today,
                tran_type="LOAN_DISBURSEMENT",
                posted_by=current_user.username,
                created_at=today
            )

            db.session.add(gl_loan_txn)

            # ---------------- TOP-UP PROCESS ----------------
            if loan_type == "topup":

                active_loan.status = "TOPPED_UP"

                active_loan.balance -= settlement_amount

                if active_loan.balance <= Decimal("0.00"):
                    active_loan.balance = Decimal("0.00")
                active_loan.closed_date = datetime.now().date()

                active_loan.closed_by = current_user.id    

                # Close old repayment schedule
                old_schedule = LoanSchedule.query.filter(
                LoanSchedule.loan_no == active_loan.loan_no,
                LoanSchedule.status == "DUE"
                ).all()

                for s in old_schedule:

                    principal_remaining = s.principal_due - s.principal_paid
                    interest_remaining = s.interest_due - s.interest_paid
                    s.principal_paid += principal_remaining
                    s.interest_paid += interest_remaining
                    s.status = "SETTLED_TOPUP"

            # ---------------- SAVE GUARANTORS ----------------
            for g in guarantors:
                db.session.add(LoanGuarantor(
                    loan_no=loan_no,
                    guarantor_no=g["member_no"],
                    member_no=member_no,
                    amount_guaranteed=g["amount_guaranteed"]
                ))

            # ---------------- GL POSTINGS ----------------
            txn_ref = f"TXN{uuid.uuid4().hex[:10].upper()}"

            # 1. Create the new loan
            loan_acct.balance += loan_amount
            gl_loan_control.balance += loan_amount

            # 2. Processing fee income
            gl_fee_income.balance += processing_fee

            # 3. Top-up settlement
            if loan_type == "topup":

                # Reduce the new loan account by the amount used to clear
                # the previous loan.

                # Clear the previous loan account
                old_loan_acct = SaccoAccount.query.filter_by(
                    account_number=active_loan.loan_account
                ).first()

                if old_loan_acct:
                    old_loan_acct.balance -= settlement_amount

            # 4. Cash paid to customer
            gl_cash.balance -= net_disbursed
            # ---------------- EMI CALCULATION ----------------
            if monthly_rate > 0:
                emi = (loan_amount * monthly_rate * (1 + monthly_rate) ** loan_period) / \
                      ((1 + monthly_rate) ** loan_period - 1)
            else:
                emi = loan_amount / loan_period

            emi = emi.quantize(Decimal('0.01'))

            # ---------------- SCHEDULE GENERATION ----------------
            principal_balance = loan_amount
            first_due_date = datetime.now().date() + relativedelta(months=1)

            for i in range(1, loan_period + 1):
                interest_due = (principal_balance * monthly_rate).quantize(Decimal('0.01'))
                principal_due = (emi - interest_due).quantize(Decimal('0.01'))

                if i == loan_period:
                    principal_due = principal_balance
                due_date = first_due_date + relativedelta(months=i - 1)

                extra_fee = processing_fee if i == 1 else Decimal('0.00')
                new_balance = (principal_balance - principal_due).quantize(Decimal('0.01'))
                total_due=(principal_due + interest_due + monthly_premium).quantize(Decimal('0.01')),

                db.session.add(LoanSchedule(
                    loan_no=new_loan.loan_no,
                    member_no=member_no,
                    installment_no=i,
                    due_date=due_date,
                    principal_due=principal_due,
                    interest_due=(interest_due + extra_fee).quantize(Decimal('0.01')),
                    principal_balance=new_balance,     # ✅ now stored
                    principal_paid=Decimal('0.00'),
                    interest_paid=Decimal('0.00'),
                    status='DUE'
                ))

                principal_balance = new_balance

            # ✅ SAVE EVERYTHING
            db.session.commit()

            # ---------------- PDF GENERATION ----------------
            schedules = LoanSchedule.query.filter_by(
                loan_no=loan_no
            ).order_by(LoanSchedule.installment_no).all()

            pdf_buffer = generate_schedule_pdf(new_loan, schedules, member)

            # ---------------- EMAIL ----------------
            try:
                if member.email:
                    send_loan_schedule_email(member, new_loan, pdf_buffer)
            except Exception as mail_error:
                current_app.logger.error(f"Loan email failed: {mail_error}")
                flash("Loan disbursed but email failed.", "warning")

            flash(f"Loan {loan_no} disbursed successfully!", "success")
            return send_file(
                    pdf_buffer,
                    as_attachment=True,
                    download_name=f"{loan_no}_Schedule.pdf",
                    mimetype="application/pdf"
                )

            return redirect(url_for('admin.loans_view'))

        except Exception as e:
            db.session.rollback()
            import traceback; traceback.print_exc()
            flash(f"Disbursement failed: {str(e)}", "danger")
            return render_template('admin/disburse_loan.html', form=form)

    return render_template('admin/disburse_loan.html', form=form)





@admin_bp.route('/loans/list', methods=['GET'])
@login_required
def list_loans():
    loans = Loan.query.all()
    return render_template('admin/list_loans.html', loans=loans)


@admin_bp.route("/loans/preview_schedule", methods=["POST"])
@login_required
def preview_loan_schedule():
    """Preview a reducing-balance loan repayment schedule before disbursement"""
    from decimal import Decimal
    from datetime import datetime, timedelta

    member_no = request.form.get("member_no")
    loan_amount = Decimal(request.form.get("loan_amount", "0"))
    loan_period = int(request.form.get("loan_period", "12"))
    annual_rate = Decimal(request.form.get("interest_rate", "15")) / 100

    monthly_rate = annual_rate / 12
    principal_balance = loan_amount
    n = loan_period
    r = monthly_rate

    # Calculate EMI
    if r == 0:
        emi = (loan_amount / n).quantize(Decimal('0.01'))
    else:
        emi = (loan_amount * r * (1 + r) ** n) / ((1 + r) ** n - 1)
        emi = emi.quantize(Decimal('0.01'))

    schedule = []
    for i in range(1, n + 1):
        interest_due = (principal_balance * r).quantize(Decimal('0.0125'))
        principal_due = (emi - interest_due).quantize(Decimal('0.0125'))

        if i == n:
            principal_due = principal_balance
            emi = principal_due + interest_due

        schedule.append({
            "installment_no": i,
            "due_date": (datetime.now() + timedelta(days=30 * i)).strftime("%Y-%m-%d"),
            "principal_due": principal_due,
            "interest_due": interest_due,
            "total_due": (principal_due + interest_due),
            "balance_after": (principal_balance - principal_due).quantize(Decimal('0.0125'))
        })
        principal_balance -= principal_due

    total_interest = sum(item["interest_due"] for item in schedule)
    total_payment = sum(item["total_due"] for item in schedule)

    return render_template(
        "admin/loan_schedule_preview.html",
        schedule=schedule,
        loan_amount=loan_amount,
        total_interest=total_interest,
        total_payment=total_payment,
        emi=emi,
        loan_period=loan_period,
        annual_rate=annual_rate * 100,
        member_no=member_no
    )
    


@admin_bp.route("/loans/schedule_pdf", methods=["POST"])
@login_required
@csrf.exempt
def download_loan_schedule_pdf():
    member_no = request.form.get("member_no")
    loan_amount = Decimal(request.form.get("loan_amount", "0"))
    loan_period = int(request.form.get("loan_period", "12"))
    annual_rate = Decimal(request.form.get("interest_rate", "12")) / 100

    monthly_rate = annual_rate / 12
    principal_balance = loan_amount
    n = loan_period
    r = monthly_rate

    # --- Calculate fixed EMI for reducing balance loan ---
    if r == 0:
        emi = (loan_amount / n).quantize(Decimal('0.01'))
    else:
        emi = (loan_amount * r * (1 + r) ** n) / ((1 + r) ** n - 1)
        emi = emi.quantize(Decimal('0.01'))

    schedule = []
    total_principal = Decimal('0.00')
    total_interest = Decimal('0.00')
    total_payment = Decimal('0.00')

    for i in range(1, n + 1):
        interest_due = (principal_balance * r).quantize(Decimal('0.01'))
        principal_due = (emi - interest_due).quantize(Decimal('0.01'))

        if i == n:
            # Adjust last installment for rounding
            principal_due = principal_balance
            emi = principal_due + interest_due

        total_principal += principal_due
        total_interest += interest_due
        total_payment += (principal_due + interest_due)

        schedule.append([
            str(i),
            (datetime.now() + timedelta(days=30 * i)).strftime("%Y-%m-%d"),
            f"{principal_due:.2f}",
            f"{interest_due:.2f}",
            f"{(principal_due + interest_due):.2f}",
            f"{(principal_balance - principal_due):.2f}",
        ])
        principal_balance -= principal_due

    # Add totals row
    schedule.append([
        "",
        "TOTALS",
        f"{total_principal:.2f}",
        f"{total_interest:.2f}",
        f"{total_payment:.2f}",
        ""
    ])

    # --- Generate PDF ---
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4))
    elements = []
    styles = getSampleStyleSheet()

    title = Paragraph("<b>Loan Repayment Schedule</b>", styles["Title"])
    info = Paragraph(
        f"Member No: {member_no}<br/>"
        f"Loan Amount: Ksh {loan_amount:,}<br/>"
        f"Loan Period: {loan_period} months<br/>"
        f"Interest Rate: {annual_rate * 100}%<br/>"
        f"Monthly Installment (EMI): Ksh {emi:,}",
        styles["Normal"]
    )

    elements.append(title)
    elements.append(Spacer(1, 0.5 * cm))
    elements.append(info)
    elements.append(Spacer(1, 0.7 * cm))

    table_data = [["#", "Due Date", "Principal (Ksh)", "Interest (Ksh)", "Total Payment (Ksh)", "Balance After (Ksh)"]] + schedule

    table = Table(table_data, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.black),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("BACKGROUND", (0, -1), (-1, -1), colors.whitesmoke),  # Total row shading
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
    ]))
    elements.append(table)

    doc.build(elements)
    pdf_value = buffer.getvalue()
    buffer.close()

    response = make_response(pdf_value)
    response.headers["Content-Type"] = "application/pdf"
    response.headers["Content-Disposition"] = f"inline; filename=LoanSchedule_{member_no}.pdf"
    return response
    
#UPLOAD TRANSACTIONS
# in sacco_app/routes/admin.py
@admin_bp.route('/upload_member_savings', methods=['GET', 'POST'])
@login_required
def upload_member_savings():
    from sacco_app.forms import UploadMemberSavingsForm
    import uuid

    form = UploadMemberSavingsForm()

    if form.validate_on_submit():
        file = form.file.data
        if not file:
            flash("Please select an Excel (.xlsx) file to upload.", "danger")
            return redirect(url_for('admin.upload_member_savings'))

        # ✅ Read Excel file
        df = pd.read_excel(file)
        required_cols = {'bank_txn_date', 'credit_amount', 'narration', 'member_no'}
        if not required_cols.issubset(df.columns):
            flash(f"Missing required columns. Expected: {', '.join(required_cols)}", "danger")
            return redirect(url_for('admin.upload_member_savings'))


        success_count = 0
        failed_rows = []

        for i, row in df.iterrows():
            member_no = str(row.get('member_no')).strip()
            narration = str(row.get('narration', '')).strip()
            bank_txn_date = row.get('bank_txn_date')
            credit_amount = Decimal(row.get('credit_amount', 0) or 0)
           

            try:
                member = Member.query.filter_by(member_no=member_no).first()
                if not member:
                    failed_rows.append({
                        'row': i+1,
                        'member_no': member_no,
                        'error': 'Member not found'
                    })
                    continue

                txn_date = pd.to_datetime(bank_txn_date).to_pydatetime() if pd.notnull(bank_txn_date) else datetime.now()

                # Get accounts
                member_savings_acc = SaccoAccount.query.filter_by(member_no=member_no, account_type='SAVINGS').first()
                cash_acc = SaccoAccount.query.filter_by(account_number='M000GL_CASH').first()
                savings_ctrl_acc = SaccoAccount.query.filter_by(account_number='M000GL_SAVINGS').first()

                if not (member_savings_acc and cash_acc and savings_ctrl_acc):
                    failed_rows.append({
                        'row': i+1,
                        'member_no': member_no,
                        'error': 'Missing required accounts'
                    })
                    continue

                # Generate transactions
                txn_no = f"TXN{uuid.uuid4().hex[:10].upper()}"

                # Debit Cash
                cash_acc.balance += credit_amount
                db.session.add(Transaction(
                    txn_no=txn_no,
                    member_no=member_no,
                    account_no=cash_acc.account_number,
                    gl_account='CASH_ACC',
                    tran_type='ASSET',
                    debit_amount=credit_amount,
                    credit_amount=Decimal('0'),
                    reference=txn_no,
                    narration=f"Deposit by {member_no} - {narration}",
                    bank_txn_date=txn_date,
                    posted_by=current_user.username,
                    running_balance=cash_acc.balance
                ))

                # Credit Member Savings
                member_savings_acc.balance += credit_amount
                db.session.add(Transaction(
                    txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
                    member_no=member_no,
                    account_no=member_savings_acc.account_number,
                    gl_account='SAVINGS',
                    tran_type='SAVINGS',
                    debit_amount=Decimal('0'),
                    credit_amount=credit_amount,
                    reference=txn_no,
                    narration=narration,
                    bank_txn_date=txn_date,
                    posted_by=current_user.username,
                    running_balance=member_savings_acc.balance,
                    created_at=datetime.now()
                ))

                # Credit Savings Control
                savings_ctrl_acc.balance += credit_amount
                db.session.add(Transaction(
                    txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
                    member_no='M000GL',
                    account_no=savings_ctrl_acc.account_number,
                    gl_account='SAVINGS_CONTROL',
                    tran_type='LIABILITY',
                    debit_amount=Decimal('0'),
                    credit_amount=credit_amount,
                    reference=txn_no,
                    narration=f"Deposit for - {member_no}",
                    bank_txn_date=txn_date,
                    posted_by=current_user.username,
                    running_balance=savings_ctrl_acc.balance,
                    created_at=datetime.now()
                ))

                db.session.commit()
                success_count += 1

            except Exception as e:
                db.session.rollback()
                failed_rows.append({
                    'row': i+1,
                    'member_no': member_no,
                    'error': str(e)
                })

        flash(f"Upload completed: {success_count} succeeded, {len(failed_rows)} failed.", 'info')

        # Pass failed rows to template
        return render_template('admin/upload_results.html', failed_rows=failed_rows, success_count=success_count)

    return render_template('admin/upload_member_savings.html', form=form)

#loan_ repayment master
@admin_bp.route('/api/member_loan_info/<member_no>')
@login_required
def api_member_loan_info(member_no):
    """Return detailed member + loan info for AJAX repayment/prepayment forms."""
    from sacco_app.models import Member, Loan, LoanSchedule, SaccoAccount
    from datetime import date

    member = Member.query.filter_by(member_no=member_no).first()
    if not member:
        return jsonify({'error': 'Member not found'}), 404

    loan = Loan.query.filter_by(member_no=member_no, status='Active').first()
    savings_acc = SaccoAccount.query.filter_by(member_no=member_no, account_type='SAVINGS').first()

    savings_balance = float(savings_acc.balance) if savings_acc else 0.0
    loan_balance = float(loan.balance) if loan else 0.0
    loan_no = loan.loan_no if loan else None

    # 🧮 Compute due amount up to today
    total_due = 0.0
    if loan:
        due_schedules = LoanSchedule.query.filter(
            LoanSchedule.loan_no == loan.loan_no,
            LoanSchedule.due_date <= date.today()
        ).all()

        total_due = sum(
            float((s.principal_due - s.principal_paid) + (s.interest_due - s.interest_paid))
            for s in due_schedules
        )

    return jsonify({
        'member_no': member.member_no,
        'member_name': member.name,
        'loan_no': loan_no,
        'loan_balance': loan_balance,
        'due_amount': round(total_due, 2),
        'savings_balance': savings_balance
    })
    #loan repayment

#loan_ repayment master
@admin_bp.route('/deposit-posting', methods=['GET', 'POST'])
@login_required
def deposit_posting():
    form = LoanRepaymentForm()
    if form.validate_on_submit():
        member_no = form.member_no.data.strip()
        amount = Decimal(form.amount.data)
        narration = form.narration.data
        bank_txn_date = form.bank_txn_date.data.strftime('%Y-%m-%d')

        # Import helper for posting repayment
        from sacco_app.utils.transactions import process_loan_repayment
        try:
            process_loan_repayment(member_no, amount, narration, bank_txn_date, current_user.username)
            flash(f"Member posting of {amount} for {member_no} posted successfully.", "success")
            return redirect(url_for('admin.deposit_posting'))
        except Exception as e:
            db.session.rollback()
            flash(f"Error posting : {str(e)}", "danger")

    return render_template('admin/deposit_posting.html', form=form)
#LOAN PREPAYMENT
@admin_bp.route('/loan-prepayment', methods=['GET', 'POST'])
@login_required
def loan_prepayment():
    """Loan prepayment form — posts directly to principal, no interest."""
    from sacco_app.utils.transactions import process_loan_prepayment
    from sacco_app import db

    form = LoanRepaymentForm()

    if form.validate_on_submit():
        try:
            msg = process_loan_prepayment(
                member_no=form.member_no.data.strip(),
                amount=form.amount.data,
                narration=form.narration.data,
                bank_txn_date=form.bank_txn_date.data.strftime("%Y-%m-%d"),
                posted_by=current_user.username
            )
            db.session.commit()
            flash(msg, "success")
            return redirect(url_for('admin.loan_prepayment'))
        except Exception as e:
            db.session.rollback()
            flash(f"Error posting prepayment: {str(e)}", "danger")

    return render_template('admin/loan_prepayment.html', form=form)
#dashboard data


# ============================================================
# UPLOAD LOAN REPAYMENTS FROM EXCEL
# ============================================================

@admin_bp.route('/upload_bank_postings', methods=['GET', 'POST'])
@login_required
def upload_bank_postings():

    """
    POSTING ENGINE

    SOURCE OF ARREARS:
        MemberMonthlyBalance

    PAYMENT PRIORITY:

        1. Interest Arrears
        2. Principal Arrears
        3. Remaining Amount -> Savings

    IMPORTANT:

        Monthly balance is the source of truth for arrears.

        Interest arrears:
            MAX(interest_due - interest_paid, 0)

        Principal arrears:
            MemberMonthlyBalance.principal_arrears

    Loan schedules are still updated after payment so that
    schedule/payment history remains consistent.

    GL POSTINGS:

        Interest:
            DR MEMBER_INTEREST
            CR M000GL_LN_INT

        Principal:
            DR MEMBER_LOAN
            CR M000GL_LOAN

        Savings remainder:
            DR MEMBER_SAVINGS
            CR M000GL_SAVINGS
    """

    from sacco_app.forms import UploadMemberSavingsForm
    from decimal import Decimal, InvalidOperation
    from datetime import datetime, date
    import pandas as pd
    import uuid

    form = UploadMemberSavingsForm()

    # ============================================================
    # HELPERS
    # ============================================================

    def money(value):
        """
        Safely convert a value to Decimal.
        """
        if value is None:
            return Decimal("0.00")

        try:
            if pd.isna(value):
                return Decimal("0.00")
        except Exception:
            pass

        try:
           return Decimal(str(value)).quantize(
                Decimal("0.01")
            )
        except (InvalidOperation, ValueError, TypeError):
            return Decimal("0.00")


    def ensure_savings(member_no):

        acc = SaccoAccount.query.filter_by(
            member_no=member_no,
            account_type="SAVINGS"
        ).first()

        if not acc:

            acc = SaccoAccount(
                member_no=member_no,
                account_number=f"{member_no}_SAVINGS",
                account_type="SAVINGS",
                balance=Decimal("0.00"),
                limit=Decimal("1000000"),
                status="active",
                created_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
                created_by=current_user.username
            )

            db.session.add(acc)
            db.session.flush()

        return acc


    def ensure_loan_ledgers(member_no):

        # --------------------------------------------------------
        # MEMBER LOAN ACCOUNT
        # --------------------------------------------------------

        loan_acc = SaccoAccount.query.filter_by(
            member_no=member_no,
            account_type="LOAN"
        ).first()

        if not loan_acc:

            loan_acc = SaccoAccount(
                member_no=member_no,
                account_number=f"{member_no}_LOAN",
                account_type="LOAN",
                balance=Decimal("0.00"),
                limit=Decimal("1000000"),
                status="active",
                created_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
                created_by=current_user.username
            )

            db.session.add(loan_acc)
            db.session.flush()


        # --------------------------------------------------------
        # MEMBER INTEREST ACCOUNT
        # --------------------------------------------------------

        int_acc = SaccoAccount.query.filter_by(
            member_no=member_no,
            account_type="INTEREST"
        ).first()

        if not int_acc:

            int_acc = SaccoAccount(
                member_no=member_no,
                account_number=f"{member_no}_INTEREST",
                account_type="INTEREST",
                balance=Decimal("0.00"),
                limit=Decimal("0"),
                status="active",
                created_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
                created_by=current_user.username
            )

            db.session.add(int_acc)
            db.session.flush()

        return loan_acc, int_acc


    # ============================================================
    # FORM PROCESSING
    # ============================================================

    if form.validate_on_submit():

        file = form.file.data

        try:
            df = pd.read_excel(file)

        except Exception:
            flash("Invalid Excel file.", "danger")
            return redirect(
                url_for('admin.upload_bank_postings')
            )


        # --------------------------------------------------------
        # REQUIRED COLUMNS
        # --------------------------------------------------------

        required = {
            "member_no",
            "credit_amount",
            "narration",
            "bank_txn_date"
        }

        if not required.issubset(df.columns):

            flash(
                "Missing required columns.",
                "danger"
            )

            return redirect(
                url_for('admin.upload_bank_postings')
            )


        # ========================================================
        # GL ACCOUNTS
        # ========================================================

        gl_savings = SaccoAccount.query.filter_by(
            account_number="M000GL_SAVINGS"
        ).first()

        gl_loan = SaccoAccount.query.filter_by(
            account_number="M000GL_LOAN"
        ).first()

        gl_interest = SaccoAccount.query.filter_by(
            account_number="M000GL_LN_INT"
        ).first()


        if not gl_savings:
            flash(
                "M000GL_SAVINGS account not found.",
                "danger"
            )
            return redirect(
                url_for('admin.upload_bank_postings')
            )


        if not gl_loan:
            flash(
                "M000GL_LOAN account not found.",
                "danger"
            )
            return redirect(
                url_for('admin.upload_bank_postings')
            )


        if not gl_interest:
            flash(
                "M000GL_LN_INT account not found.",
                "danger"
            )
            return redirect(
                url_for('admin.upload_bank_postings')
            )


        success = 0
        failed = []


        # ========================================================
        # PROCESS EACH BANK ROW
        # ========================================================

        for idx, row in df.iterrows():

            try:

                # =================================================
                # BASIC DATA
                # =================================================

                member_no = str(
                    row["member_no"]
                ).strip()


                narration = str(
                    row["narration"] or ""
                )


                amount = money(
                    row["credit_amount"]
                )


                if amount <= 0:

                    raise Exception(
                        "Credit amount must be greater than zero."
                    )


                # =================================================
                # TRANSACTION DATE
                # =================================================

                if pd.isna(row["bank_txn_date"]):

                    txn_date = datetime.utcnow()

                else:

                    txn_date = pd.to_datetime(
                        row["bank_txn_date"]
                    ).to_pydatetime()


                posting_year = txn_date.year
                posting_month = txn_date.month


                # =================================================
                # MEMBER
                # =================================================

                member = Member.query.filter_by(
                    member_no=member_no
                ).first()

                if not member:

                    raise Exception(
                        f"Member {member_no} not found."
                    )


                # =================================================
                # TRANSACTION REFERENCE
                # =================================================

                txn_ref = (
                    f"UP{uuid.uuid4().hex[:10].upper()}"
                )


                remaining = amount


                # =================================================
                # SAVINGS LEDGER
                # =================================================

                m_savings = ensure_savings(
                    member_no
                )


                # =================================================
                # ACTIVE LOAN
                # =================================================

                loan = Loan.query.filter_by(
                    member_no=member_no,
                    status="Active"
                ).first()


                # =================================================
                # CASE 1
                # NO ACTIVE LOAN
                #
                # FULL PAYMENT -> SAVINGS
                # =================================================

                if not loan:

                    with db.session.no_autoflush:

                        # -----------------------------------------
                        # DR MEMBER SAVINGS
                        # -----------------------------------------

                        m_savings.balance += remaining

                        m_savings.updated_at = datetime.utcnow()

                        db.session.add(m_savings)


                        db.session.add(
                            Transaction(
                                txn_no=(
                                    f"TXN"
                                    f"{uuid.uuid4().hex[:12].upper()}"
                                ),
                                member_no=member_no,
                                account_no=m_savings.account_number,
                                gl_account="SAVINGS",
                                tran_type="LIABILITY",
                                debit_amount=Decimal("0.00"),
                                credit_amount=remaining,
                                running_balance=m_savings.balance,
                                reference=txn_ref,
                                narration=narration,
                                bank_txn_date=txn_date,
                                posted_by=current_user.username
                            )
                        )


                        # -----------------------------------------
                        # CR SAVINGS CONTROL
                        # -----------------------------------------

                        gl_savings.balance += remaining

                        gl_savings.updated_at = datetime.utcnow()

                        db.session.add(gl_savings)


                        db.session.add(
                            Transaction(
                                txn_no=(
                                    f"TXN"
                                    f"{uuid.uuid4().hex[:12].upper()}"
                                ),
                                member_no="M000GL",
                                account_no=gl_savings.account_number,
                                gl_account="SAVINGS_CONTROL",
                                tran_type="LIABILITY",
                                debit_amount=Decimal("0.00"),
                                credit_amount=remaining,
                                running_balance=gl_savings.balance,
                                reference=txn_ref,
                                narration=(
                                    f"Savings control - {narration}"
                                ),
                                bank_txn_date=txn_date,
                                posted_by=current_user.username
                            )
                        )


                    db.session.commit()

                    success += 1

                    continue


                # =================================================
                # CASE 2
                # ACTIVE LOAN
                # =================================================

                m_loan, m_interest = ensure_loan_ledgers(
                    member_no
                )


                # =================================================
                # CURRENT MEMBER MONTHLY BALANCE
                #
                # THIS IS NOW THE SOURCE OF TRUTH FOR ARREARS
                # =================================================

                monthly_balance = (
                    MemberMonthlyBalance.query
                    .filter_by(
                        member_no=member_no,
                        year=posting_year,
                        month=posting_month
                    )
                    .first()
                )


                if not monthly_balance:

                    raise Exception(
                        f"No monthly balance found for "
                        f"{member_no} for "
                        f"{posting_year}-{posting_month:02d}. "
                        f"Run the monthly balance procedure first."
                    )


                # =================================================
                # GET ARREARS FROM MONTHLY BALANCE
                # =================================================

                # -------------------------------------------------
                # PRINCIPAL ARREARS
                # -------------------------------------------------

                principal_arrears = money(
                    getattr(
                        monthly_balance,
                        "principal_arrears",
                        0
                    )
                )


                # Never allow negative principal arrears

                if principal_arrears < 0:

                    principal_arrears = Decimal("0.00")


                # -------------------------------------------------
                # INTEREST ARREARS
                #
                # Interest arrears =
                #     Interest Due - Interest Paid
                #
                # Never allow negative interest arrears.
                # -------------------------------------------------

                interest_due = money(
                    monthly_balance.interest_due
                )

                interest_paid = money(
                    monthly_balance.interest_paid
                )


                interest_arrears = (
                    interest_due
                    - interest_paid
                )


                if interest_arrears < 0:

                    interest_arrears = Decimal("0.00")


                # =================================================
                # ACTUAL LOAN LEDGER BALANCE
                # =================================================

                outstanding_loan_balance = money(
                    m_loan.balance
                )


                if outstanding_loan_balance < 0:

                    outstanding_loan_balance = Decimal("0.00")


                # =================================================
                # GET OVERDUE SCHEDULES
                #
                # SCHEDULES ARE NO LONGER USED TO CALCULATE
                # THE ARREARS AMOUNT.
                #
                # They are only used to record the payment.
                # =================================================

                schedules = (
                    LoanSchedule.query
                    .filter(
                        LoanSchedule.loan_no == loan.loan_no,
                        LoanSchedule.status.in_(
                            ["DUE", "PARTIAL"]
                        ),
                        LoanSchedule.due_date < txn_date.date()
                    )
                    .order_by(
                        LoanSchedule.due_date.asc()
                    )
                    .all()
                )


                # =================================================
                # 1. PAY INTEREST ARREARS
                # =================================================

                interest_payment = min(
                    remaining,
                    interest_arrears
                )


                if interest_payment > 0:

                    remaining -= interest_payment


                    # ---------------------------------------------
                    # MEMBER INTEREST LEDGER
                    # DR MEMBER INTEREST
                    # ---------------------------------------------

                    m_interest.balance -= (
                        interest_payment
                    )

                    m_interest.updated_at = datetime.utcnow()

                    db.session.add(m_interest)


                    db.session.add(
                        Transaction(
                            txn_no=(
                                f"TXN"
                                f"{uuid.uuid4().hex[:12].upper()}"
                            ),
                            member_no=member_no,
                            account_no=m_interest.account_number,
                            gl_account="MEMBER_INTEREST",
                            tran_type="ASSET",
                            debit_amount=interest_payment,
                            credit_amount=Decimal("0.00"),
                            running_balance=m_interest.balance,
                            reference=txn_ref,
                            narration=(
                                f"Interest arrears paid - "
                                f"{narration}"
                            ),
                            bank_txn_date=txn_date,
                            posted_by=current_user.username
                        )
                    )


                    # ---------------------------------------------
                    # INTEREST CONTROL
                    # CR M000GL_LN_INT
                    # ---------------------------------------------

                    gl_interest.balance += (
                        interest_payment
                    )

                    gl_interest.updated_at = datetime.utcnow()

                    db.session.add(gl_interest)


                    db.session.add(
                        Transaction(
                            txn_no=(
                                f"TXN"
                                f"{uuid.uuid4().hex[:12].upper()}"
                            ),
                            member_no="M000GL",
                            account_no=gl_interest.account_number,
                            gl_account="LOAN_INTEREST_CONTROL",
                            tran_type="INCOME",
                            debit_amount=Decimal("0.00"),
                            credit_amount=interest_payment,
                            running_balance=gl_interest.balance,
                            reference=txn_ref,
                            narration=(
                                "Interest control credit"
                            ),
                            bank_txn_date=txn_date,
                            posted_by=current_user.username
                        )
                    )


                    # ---------------------------------------------
                    # APPLY INTEREST PAYMENT TO SCHEDULES
                    #
                    # The amount comes from monthly balance.
                    # Schedules only receive the payment.
                    # ---------------------------------------------

                    schedule_interest_remaining = (
                        interest_payment
                    )


                    for sched in schedules:

                        if schedule_interest_remaining <= 0:
                            break


                        schedule_interest_due = (
                            money(sched.interest_due)
                            - money(sched.interest_paid)
                        )


                        if schedule_interest_due <= 0:
                            continue


                        pay = min(
                            schedule_interest_remaining,
                            schedule_interest_due
                        )


                        sched.interest_paid = (
                            money(sched.interest_paid)
                            + pay
                        )


                        schedule_interest_remaining -= pay


                        db.session.add(sched)


                # =================================================
                # 2. PAY PRINCIPAL ARREARS
                # =================================================

                principal_payment = min(
                    remaining,
                    principal_arrears,
                    outstanding_loan_balance
                )


                if principal_payment > 0:

                    remaining -= principal_payment


                    outstanding_loan_balance -= (
                        principal_payment
                    )


                    # ---------------------------------------------
                    # MEMBER LOAN
                    # DR MEMBER LOAN
                    # ---------------------------------------------

                    m_loan.balance -= (
                        principal_payment
                    )

                    m_loan.updated_at = datetime.utcnow()

                    db.session.add(m_loan)


                    db.session.add(
                        Transaction(
                            txn_no=(
                                f"TXN"
                                f"{uuid.uuid4().hex[:12].upper()}"
                            ),
                            member_no=member_no,
                            account_no=m_loan.account_number,
                            gl_account="MEMBER_LOAN",
                            tran_type="ASSET",
                            debit_amount=principal_payment,
                            credit_amount=Decimal("0.00"),
                            running_balance=m_loan.balance,
                            reference=txn_ref,
                            narration=(
                                f"Principal arrears paid - "
                                f"{narration}"
                            ),
                            bank_txn_date=txn_date,
                            posted_by=current_user.username
                        )
                    )


                    # ---------------------------------------------
                    # LOAN CONTROL
                    # CR M000GL_LOAN
                    # ---------------------------------------------

                    gl_loan.balance -= (
                        principal_payment
                    )

                    gl_loan.updated_at = datetime.utcnow()

                    db.session.add(gl_loan)


                    db.session.add(
                        Transaction(
                            txn_no=(
                                f"TXN"
                                f"{uuid.uuid4().hex[:12].upper()}"
                            ),
                            member_no="M000GL",
                            account_no=gl_loan.account_number,
                            gl_account="LOAN_CONTROL",
                            tran_type="ASSET",
                            debit_amount=Decimal("0.00"),
                            credit_amount=principal_payment,
                            running_balance=gl_loan.balance,
                            reference=txn_ref,
                            narration=(
                                "Loan control credit"
                            ),
                            bank_txn_date=txn_date,
                            posted_by=current_user.username
                        )
                    )


                    # ---------------------------------------------
                    # APPLY PRINCIPAL PAYMENT TO SCHEDULES
                    #
                    # Again, the amount comes from the monthly
                    # balance. Schedules only record the payment.
                    # ---------------------------------------------

                    schedule_principal_remaining = (
                        principal_payment
                    )


                    for sched in schedules:

                        if schedule_principal_remaining <= 0:
                            break


                        schedule_principal_due = (
                            money(sched.principal_due)
                            - money(sched.principal_paid)
                        )


                        if schedule_principal_due <= 0:
                            continue


                        pay = min(
                            schedule_principal_remaining,
                            schedule_principal_due
                        )


                        sched.principal_paid = (
                            money(sched.principal_paid)
                            + pay
                        )


                        schedule_principal_remaining -= pay


                        db.session.add(sched)


                # =================================================
                # 3. UPDATE SCHEDULE STATUS
                # =================================================

                for sched in schedules:

                    schedule_interest_balance = (
                        money(sched.interest_due)
                        - money(sched.interest_paid)
                    )


                    schedule_principal_balance = (
                        money(sched.principal_due)
                        - money(sched.principal_paid)
                    )


                    if schedule_interest_balance < 0:

                        schedule_interest_balance = (
                            Decimal("0.00")
                        )


                    if schedule_principal_balance < 0:

                        schedule_principal_balance = (
                            Decimal("0.00")
                        )


                    if (
                        schedule_interest_balance <= 0
                        and
                        schedule_principal_balance <= 0
                    ):

                        sched.status = "PAID"

                    else:

                        sched.status = "PARTIAL"


                    db.session.add(sched)


                # =================================================
                # UPDATE LOAN MASTER
                # =================================================

                loan.balance = (
                    outstanding_loan_balance
                )


                if loan.balance <= 0:

                    loan.balance = Decimal("0.00")
                    loan.status = "Cleared"


                db.session.add(loan)


                # =================================================
                # 4. REMAINDER -> SAVINGS
                # =================================================

                if remaining > 0:

                    with db.session.no_autoflush:

                        # -----------------------------------------
                        # MEMBER SAVINGS
                        # -----------------------------------------

                        m_savings.balance += remaining

                        m_savings.updated_at = datetime.utcnow()

                        db.session.add(m_savings)


                        db.session.add(
                            Transaction(
                                txn_no=(
                                    f"TXN"
                                    f"{uuid.uuid4().hex[:12].upper()}"
                                ),
                                member_no=member_no,
                                account_no=m_savings.account_number,
                                gl_account="SAVINGS",
                                tran_type="LIABILITY",
                                debit_amount=Decimal("0.00"),
                                credit_amount=remaining,
                                running_balance=m_savings.balance,
                                reference=txn_ref,
                                narration=(
                                    f"Remainder to savings - "
                                    f"{narration}"
                                ),
                                bank_txn_date=txn_date,
                                posted_by=current_user.username
                            )
                        )


                        # -----------------------------------------
                        # SAVINGS CONTROL
                        # -----------------------------------------

                        gl_savings.balance += remaining

                        gl_savings.updated_at = datetime.utcnow()

                        db.session.add(gl_savings)


                        db.session.add(
                            Transaction(
                                txn_no=(
                                    f"TXN"
                                    f"{uuid.uuid4().hex[:12].upper()}"
                                ),
                                member_no="M000GL",
                                account_no=gl_savings.account_number,
                                gl_account="SAVINGS_CONTROL",
                                tran_type="LIABILITY",
                                debit_amount=Decimal("0.00"),
                                credit_amount=remaining,
                                running_balance=gl_savings.balance,
                                reference=txn_ref,
                                narration=(
                                    "Savings control credit"
                                ),
                                bank_txn_date=txn_date,
                                posted_by=current_user.username
                            )
                        )


                # =================================================
                # COMMIT
                # =================================================

                db.session.commit()

                success += 1


            except Exception as e:

                db.session.rollback()

                failed.append({
                    "row": idx + 1,
                    "member_no": row.get("member_no"),
                    "error": str(e)
                })


        # ========================================================
        # RESULTS
        # ========================================================

        return render_template(
            "admin/upload_results.html",
            failed_rows=failed,
            success_count=success
        )


    # ============================================================
    # GET
    # ============================================================

    return render_template(
        "admin/upload_bank_postings.html",
        form=form
    )

##PAR dashboard
def get_par_metrics():
    sql = """
    WITH arrears_loans AS (
        SELECT DISTINCT l.loan_no, l.balance
        FROM loans l
        JOIN loan_schedules ls
            ON ls.loan_no = l.loan_no
        WHERE
            l.status IN ('Active')
            AND ls.due_date < CURRENT_DATE
            AND (
                COALESCE(ls.principal_paid,0)
              + COALESCE(ls.interest_paid,0)
            ) < (
                COALESCE(ls.principal_due,0)
              + COALESCE(ls.interest_due,0)
            )
    )
    SELECT
        (SELECT SUM(balance)
         FROM loans
         WHERE status IN ('Active')
        ) AS total_portfolio,

        (SELECT SUM(balance)
         FROM arrears_loans
        ) AS portfolio_at_risk;
    """
    r = db.session.execute(text(sql)).fetchone()

    total = r.total_portfolio or 0
    risk = r.portfolio_at_risk or 0
    par = round((risk / total * 100), 2) if total else 0

    return total, risk, par   

#dashboardrds
@admin_bp.route('/dashboard')
@login_required
def dashboard():
    """Admin dashboard summary."""
    from sacco_app.models import Member, SaccoAccount, Loan, LoanSchedule
    from sqlalchemy import func, or_, text
    from datetime import date, timedelta

    # Helper to format money
    def fmt(n):
        return f"{float(n or 0):,.2f}"
    total_portfolio, portfolio_at_risk, par_percentage = get_par_metrics()
    # ----------------------------
    # 1. TOTAL MEMBERS
    # ----------------------------
    total_members = Member.query.filter(Member.member_no != 'M000GL').count()
    # ----------------------------
    # 2. TOTAL SAVINGS
    # ----------------------------
    total_savings = db.session.query(
        func.coalesce(func.sum(SaccoAccount.balance), 0)
    ).filter(
        SaccoAccount.account_type == 'SAVINGS',
        SaccoAccount.account_number != 'M000GL_SAVINGS'
    ).scalar()

    # ----------------------------
    # 3. TOTAL SHARE CAPITAL
    # ----------------------------
    total_share_capital = db.session.query(
        func.coalesce(func.sum(SaccoAccount.balance), 0)
    ).filter(SaccoAccount.account_type == 'SHARE_CAPITAL',
    SaccoAccount.member_no != 'M000GL').scalar()

    # ----------------------------
    # 4. TOTAL LOANS OUTSTANDING
    # ----------------------------
    total_loans = db.session.query(
        func.coalesce(func.sum(Loan.balance), 0)
    ).filter(
        Loan.status.in_(['Active', 'Disbursed'])
    ).scalar()

    # ----------------------------
    # 5. MEMBERS WITH ZERO SAVINGS BALANCE
    # ----------------------------
    members_zero_balance = db.session.execute(
        text("""
            SELECT COUNT(*) FROM (
                SELECT m.member_no, COALESCE(SUM(s.balance), 0) AS bal
                FROM members m
                LEFT JOIN sacco_accounts s 
                    ON m.member_no = s.member_no 
                    AND s.account_type = 'SAVINGS'
                GROUP BY m.member_no
                HAVING COALESCE(SUM(s.balance), 0) = 0
            ) x;
        """)
    ).scalar()

    # ----------------------------
    # 6. INSTALLMENT DUE THIS MONTH
    # ----------------------------
    installment_due = db.session.query(
        func.coalesce(func.sum(
            (LoanSchedule.principal_due - LoanSchedule.principal_paid) +
            (LoanSchedule.interest_due - LoanSchedule.interest_paid)
        ), 0)
    ).filter(
        func.date_trunc('month', LoanSchedule.due_date) ==
        func.date_trunc('month', date.today()),
        LoanSchedule.status != 'PAID'
    ).scalar()

    # ----------------------------
    # 7. PRINCIPAL ARREARS (OVERDUE)
    # ----------------------------
    principal_arrears = db.session.query(
        func.coalesce(func.sum(
            LoanSchedule.principal_due - LoanSchedule.principal_paid
        ), 0)
    ).filter(
        LoanSchedule.due_date < date.today(),
        LoanSchedule.status != 'PAID'
    ).scalar()

    # ----------------------------
    # 8. INTEREST ARREARS (OVERDUE)
    # ----------------------------
    interest_arrears = db.session.query(
        func.coalesce(func.sum(
            LoanSchedule.interest_due - LoanSchedule.interest_paid
        ), 0)
    ).filter(
        LoanSchedule.due_date < date.today(),
        LoanSchedule.status != 'PAID'
    ).scalar()

    # ----------------------------
    # 9. LOANS NOT PAID IN LAST 2 MONTHS (Using loan_no)
    # ----------------------------
    two_months_ago = date.today() - timedelta(days=60)

    recent_paid_loans = db.session.query(LoanSchedule.loan_no).filter(
        LoanSchedule.due_date >= two_months_ago,
        or_(LoanSchedule.principal_paid > 0, LoanSchedule.interest_paid > 0)
    ).distinct()

    loans_not_paid_2_months = db.session.query(Loan.loan_no).filter(
        Loan.status.in_(['Active', 'Disbursed']),
        ~Loan.loan_no.in_(recent_paid_loans)
    ).count()

    # ----------------------------
    # SEND ALL TO TEMPLATE
    # ----------------------------
    return render_template(
        'admin/dashboard.html',
        total_members=total_members,
        total_savings=fmt(total_savings),
        total_share_capital=fmt(total_share_capital),
        total_loans=fmt(total_loans),

        members_zero_balance=members_zero_balance,
        installment_due=fmt(installment_due),

        principal_arrears=fmt(principal_arrears),
        interest_arrears=fmt(interest_arrears),

        loans_not_paid_2_months=loans_not_paid_2_months,
        total_portfolio=total_portfolio,
        portfolio_at_risk=portfolio_at_risk,
        par_percentage=par_percentage
    )

@admin_bp.route('/reports/member-statement', methods=['GET'])
@login_required
def member_statement():

    form = MemberStatementForm()

    today = date.today()

    # Default From Date: 1st January of current year
    form.from_date.data = date(today.year, 1, 1)

    # Default To Date: Today
    form.to_date.data = today

    return render_template(
        "admin/member_statement.html",
        form=form
    )

##from sqlalchemy import text
from collections import defaultdict

def get_member_statement(member_no, from_date, to_date):
    opening_savings = (
    Transaction.query
    .filter(
        Transaction.member_no == member_no,
        Transaction.gl_account == "SAVINGS",
        Transaction.bank_txn_date < from_date
    )
    .order_by(
        Transaction.bank_txn_date.desc(),
        Transaction.id.desc()
    )
    .first()
    )

    opening_savings_balance = (
        float(opening_savings.running_balance)
        if opening_savings else 0.00
    )
# ==========================================================
# OPENING LOAN BALANCE
# ==========================================================

    opening_loan_txn = (
        Transaction.query
        .filter(
            Transaction.member_no == member_no,
            Transaction.gl_account == "MEMBER_LOAN",
            Transaction.bank_txn_date < from_date
        )
        .order_by(
            Transaction.bank_txn_date.desc(),
            Transaction.id.desc()
        )
        .first()
    )

    if opening_loan_txn:

        # Last repayment before statement
        opening_loan_balance = float(
            opening_loan_txn.running_balance or 0
        )

    else:

        # Get the latest active loan
        loan = (
            Loan.query
            .filter(
                Loan.member_no == member_no,
                Loan.status == "Active"
            )
            .order_by(
                Loan.disbursed_date.desc()
            )
            .first()
        )

        if loan:

            # Loan did not exist at the beginning of the statement
            if loan.disbursed_date > from_date:

                opening_loan_balance = 0.00

            else:

                current_balance = float(loan.balance or 0)

                principal_paid = (
                    db.session.query(
                        db.func.coalesce(
                            db.func.sum(Transaction.debit_amount),
                            0
                        )
                    )
                    .filter(
                        Transaction.member_no == member_no,
                        Transaction.gl_account == "MEMBER_LOAN",
                        Transaction.bank_txn_date >= from_date,
                        Transaction.bank_txn_date <= to_date
                    )
                    .scalar()
                )

                opening_loan_balance = (
                    current_balance +
                    float(principal_paid)
                )

        else:

            opening_loan_balance = 0.00    
    last_savings_balance = opening_savings_balance
    last_loan_balance = opening_loan_balance
    
    transactions = (
        Transaction.query
        .filter(
            Transaction.member_no == member_no,
            Transaction.bank_txn_date >= from_date,
            Transaction.bank_txn_date <= to_date,
        )
        .order_by(
            Transaction.bank_txn_date.asc(),
            Transaction.id.asc()
        )
        .all()
    )

    grouped = defaultdict(list)

    # Group all postings belonging to the same deposit
    for tx in transactions:
        grouped[tx.reference].append(tx)

    # Sort deposits by date
    sorted_groups = sorted(
        grouped.items(),
        key=lambda item: item[1][0].bank_txn_date
    )

    statement = []

    statement.append({

    "description": "Balance B/F",

    "date": None,

    "reference": "",

    "deposit": 0,

    "interest": 0,

    "loan": 0,

    "savings": 0,

    "saving_balance": opening_savings_balance,

    "loan_balance": opening_loan_balance

    })

    total_deposit = 0
    total_interest = 0
    total_loan = 0
    total_savings = 0

    # Remember previous balances
    last_savings_balance = opening_savings_balance
    last_loan_balance = opening_loan_balance

    for reference, postings in sorted_groups:
        deposit_date = postings[0].bank_txn_date

        interest_paid = 0.0
        loan_paid = 0.0
        savings_deposit = 0.0
        savings_withdrawal = 0.0

        savings_balance = None
        loan_balance = None

        amount_deposited = 0.0 
        
        loan_disbursed = any(
                    x.gl_account == "MEMBER_LOAN"
                    and float(x.credit_amount or 0) > 0
                    for x in postings
                )

        for p in postings:

            debit = float(p.debit_amount or 0)
            credit = float(p.credit_amount or 0)

            # Interest repayment
            if p.gl_account in ("MEMBER_INTEREST"):
                interest_paid += debit

            # Principal repayment
            elif p.gl_account == "MEMBER_LOAN":
                # Loan repayment
                if debit > 0:
                    loan_paid += debit

                # Loan disbursement
                elif credit > 0:
                    loan_balance = float(p.running_balance or 0)

                if p.running_balance is not None:
                    loan_balance = float(p.running_balance)

     

            # Member savings account
            elif p.gl_account == "SAVINGS":

                if credit > 0:
                    # Normal deposit into savings
                    amount_deposited = credit
                    savings_deposit = credit

                elif debit > 0:
                    # Loan paid from existing savings
                    amount_deposited = 0
                    savings_withdrawal = debit
                    savings_deposit = -debit

                if p.running_balance is not None:
                    savings_balance = float(p.running_balance)

        # ------------------------------------------------------------------
        # BUSINESS RULES
        # ------------------------------------------------------------------

        # Case 1
        # Deposit went entirely to loan & interest
        # (No savings movement)
        if (
            amount_deposited == 0
            and savings_withdrawal == 0
            and (loan_paid > 0 or interest_paid > 0)
        ):
            amount_deposited = loan_paid + interest_paid


        # Case 2
        # Deposit partly paid loan and remainder went to savings
        elif amount_deposited >0: 
            amount_deposited = (
                loan_paid
                + interest_paid
                + savings_deposit
            )
                   

        # Case 3
        # Loan paid from existing savings
        elif savings_withdrawal > 0:
            amount_deposited = 0
            savings_deposit = -savings_withdrawal


        # Carry balances forward
        if savings_balance is None:
            savings_balance = last_savings_balance
        else:
            last_savings_balance = savings_balance

        if loan_balance is None:
            loan_balance = last_loan_balance
        else:
            last_loan_balance = loan_balance


        # Skip empty references
        if (
            amount_deposited == 0
            and loan_paid == 0
            and interest_paid == 0
            and savings_deposit == 0    
            and not loan_disbursed

        ):
            continue

        total_deposit += amount_deposited
        total_interest += interest_paid
        total_loan += loan_paid
        total_savings += savings_deposit

        statement.append({

            "date": deposit_date,
            "reference": reference,
            "deposit": amount_deposited,
            "interest": interest_paid,
            "loan": loan_paid,
            "savings": savings_deposit,
            "saving_balance": savings_balance,
            "loan_balance": loan_balance

        })
        
    totals = {
        "deposit": total_deposit,
        "interest": total_interest,
        "loan": total_loan,
        "savings": total_savings
    }

    return statement, totals
    
    
##view new statement;

@admin_bp.route('/reports/member-statement/view', methods=['POST'])
@login_required
def member_statement_view():

    member_no = request.form.get("member_no")
    from_date = datetime.strptime(
        request.form.get("from_date"),
        "%Y-%m-%d"
    ).date()

    to_date = datetime.strptime(
        request.form.get("to_date"),
        "%Y-%m-%d"
    ).date()

    member = Member.query.filter_by(
        member_no=member_no
    ).first()

    if not member:
        flash("Member not found.", "danger")
        return redirect(url_for("admin.member_statement"))

    statement, totals = get_member_statement(
        member_no,
        from_date,
        to_date
    )

    return render_template(
        "admin/member_statement_view.html",
        member=member,
        from_date=from_date,
        to_date=to_date,
        statement=statement,
        totals=totals
    )
    
    
##view individual transactions

@admin_bp.route('/reports/member-statement/details/<reference>')
@login_required
def member_statement_details(reference):

    transactions = (
        Transaction.query
        .filter_by(reference=reference)
        .order_by(Transaction.id.asc())
        .all()
    )

    rows = []

    for t in transactions:

        rows.append({

            "date": t.bank_txn_date.strftime("%d-%b-%Y"),

            "description": t.narration,

            "gl_account": t.gl_account,

            "debit": float(t.debit_amount or 0),

            "credit": float(t.credit_amount or 0)

        })

    return jsonify(rows)    
####new pdf code 


@admin_bp.route('/reports/member-statement/pdf', methods=['POST'])
@login_required
def member_statement_pdf():

    from io import BytesIO
    from datetime import datetime, date

    from flask import current_app, send_file
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import (
        SimpleDocTemplate,
        Paragraph,
        Table,
        TableStyle,
        Spacer,
        Image
    )

    # ---------------------------------------------------
    # Get Parameters
    # ---------------------------------------------------

    member_no = (request.form.get("member_no") or "").strip()
    start_str = request.form.get("from_date")
    end_str = request.form.get("to_date")

    today = date.today()

    if not member_no:
        flash("Member Number is required.", "warning")
        return redirect(url_for("admin.member_statement"))

    start_date = (
        datetime.strptime(start_str, "%Y-%m-%d").date()
        if start_str else date(today.year - 1, 1, 1)
    )

    end_date = (
        datetime.strptime(end_str, "%Y-%m-%d").date()
        if end_str else today
    )

    # ---------------------------------------------------
    # Member Details
    # ---------------------------------------------------

    member = Member.query.filter_by(
        member_no=member_no
    ).first()

    if not member:

        flash("Member not found.", "danger")

        return redirect(
            url_for("admin.member_statement")
        )

    # ---------------------------------------------------
    # Statement Data
    # ---------------------------------------------------

    statement, totals = get_member_statement(
        member_no,
        start_date,
        end_date
    )

    if len(statement) == 0:

        flash(
            "No transactions found for the selected period.",
            "warning"
        )

        return redirect(
            url_for("admin.member_statement")
        )

    # ---------------------------------------------------
    # PDF Setup
    # ---------------------------------------------------

    buffer = BytesIO()

    filename = (
        f"MEMBER_STATEMENT_"
        f"{member.member_no}_"
        f"{start_date}_TO_{end_date}.pdf"
    )

    doc = SimpleDocTemplate(

        buffer,

        pagesize=A4,

        leftMargin=1.5 * cm,
        rightMargin=1.5 * cm,

        topMargin=2 * cm,
        bottomMargin=2 * cm

    )

    styles = getSampleStyleSheet()

    header_style = ParagraphStyle(

        "header",

        parent=styles["Heading1"],

        fontSize=14,

        textColor=colors.HexColor("#002060"),

        alignment=TA_LEFT

    )

    sub_style = ParagraphStyle(

        "sub",

        parent=styles["Normal"],

        fontSize=10,

        textColor=colors.grey,

        spaceAfter=3

    )

    story = []

    # ===================================================
    # (Logo + Header + Member Information)
    # ===================================================
    # PROFESSIONAL HEADER
    # ======================================================

    logo_path = current_app.root_path + "/static/img/logo.png"

    try:
        logo = Image(
            logo_path,
            width=2.8 * cm,
            height=2.8 * cm
        )
    except Exception:
        logo = Paragraph("LOGO", styles["Normal"])


    header_info = [

        [Paragraph(
            "<b>PCEA CHAIRETE SACCO LTD</b>",
            ParagraphStyle(
                "sacco_name",
                parent=styles["Heading2"],
                fontSize=15,
                textColor=colors.HexColor("#002060")
            )
        )],

        [Paragraph(
            "<b>MEMBER STATEMENT</b>",
            ParagraphStyle(
                "title",
                parent=styles["Heading3"],
                alignment=1
            )
        )],

        [Paragraph(
            f"<b>Member No :</b> {member.member_no}",
            sub_style
        )],

        [Paragraph(
            f"<b>Member Name :</b> {member.name}",
            sub_style
        )],

        [Paragraph(
            f"<b>Statement Period :</b> "
            f"{start_date.strftime('%d-%b-%Y')} "
            f"to "
            f"{end_date.strftime('%d-%b-%Y')}",
            sub_style
        )],

        [Paragraph(
            f"<b>Generated :</b> "
            f"{datetime.now().strftime('%d-%b-%Y %H:%M')}",
            sub_style
        )]

    ]

    header_table = Table(

        [[logo, Table(header_info)]],

        colWidths=[3 * cm, 14 * cm]

    )

    header_table.setStyle(TableStyle([

        ('VALIGN', (0,0), (-1,-1), 'TOP'),

        ('LEFTPADDING', (0,0), (-1,-1), 0),

        ('RIGHTPADDING', (0,0), (-1,-1), 0),

    ]))

    story.append(header_table)

    story.append(Spacer(1,10))

    # ======================================================
    # TRANSACTION TABLE
    # ======================================================

    table_data = [[

        "Date",

        "Deposit",

        "Interest",

        "Loan",

        "Savings",

        "Savings Balance",

        "Loan Balance"

    ]]

    for row in statement:

        # ------------------------------------------------
        # Balance Brought Forward
        # ------------------------------------------------
        if row.get("description") == "Balance B/F":

            table_data.append([

                "Balance B/F",

                "",

                "",

                "",

                "",

                f"{row['saving_balance']:,.2f}",

                f"{row['loan_balance']:,.2f}"

            ])

        # ------------------------------------------------
        # Normal transaction
        # ------------------------------------------------
        else:

            table_data.append([

                row["date"].strftime("%d-%b-%Y"),

                f"{row['deposit']:,.2f}",

                f"{row['interest']:,.2f}",

                f"{row['loan']:,.2f}",

                f"{row['savings']:,.2f}",

                f"{row['saving_balance']:,.2f}"
                if row["saving_balance"] is not None
                else "",

                f"{row['loan_balance']:,.2f}"
                if row["loan_balance"] is not None
                else ""

            ])

    table = Table(

        table_data,

        repeatRows=1,

        colWidths=[

            2.4 * cm,

            2.7 * cm,

            2.5 * cm,

            2.5 * cm,

            2.5 * cm,

            3.0 * cm,

            3.0 * cm

        ]

    )

    table.setStyle(TableStyle([

        ('BACKGROUND',(0,0),(-1,0),colors.HexColor("#002060")),

        ('TEXTCOLOR',(0,0),(-1,0),colors.white),

        ('FONTNAME',(0,0),(-1,0),'Helvetica-Bold'),

        ('FONTSIZE',(0,0),(-1,-1),8),

        ('GRID',(0,0),(-1,-1),0.25,colors.grey),

        ('ALIGN',(1,1),(-1,-1),'RIGHT'),

        ('VALIGN',(0,0),(-1,-1),'MIDDLE'),

        ('ROWBACKGROUNDS',

            (0,1),

            (-1,-1),

            [colors.white, colors.whitesmoke]

        )

    ]))

    story.append(table)

    story.append(Spacer(1,15))

    # ======================================================
    # PART C STARTS HERE
    # ======================================================
    # SUMMARY
    # ======================================================

    summary_data = [

        ["Description", "Amount (KSh)"],

        ["Total Deposits", f"{totals['deposit']:,.2f}"],

        ["Interest Paid", f"{totals['interest']:,.2f}"],

        ["Loan Paid", f"{totals['loan']:,.2f}"],

        ["Savings Deposited", f"{totals['savings']:,.2f}"]

    ]

    summary_table = Table(
        summary_data,
        colWidths=[9*cm,5*cm]
    )

    summary_table.setStyle(TableStyle([

        ('BACKGROUND',(0,0),(-1,0),colors.HexColor("#002060")),

        ('TEXTCOLOR',(0,0),(-1,0),colors.white),

        ('FONTNAME',(0,0),(-1,0),'Helvetica-Bold'),

        ('FONTNAME',(0,1),(-1,-1),'Helvetica'),

        ('GRID',(0,0),(-1,-1),0.25,colors.grey),

        ('ALIGN',(1,1),(-1,-1),'RIGHT'),

        ('BOTTOMPADDING',(0,0),(-1,0),8)

    ]))

    story.append(summary_table)

    story.append(Spacer(1,20))

    # ======================================================
    # SIGNATURES
    # ======================================================

    signature_table = Table(

        [[

            "Prepared By\n\n________________________",

            "Verified By\n\n________________________"

        ]],

        colWidths=[8*cm,8*cm]

    )

    signature_table.setStyle(TableStyle([

        ('FONTNAME',(0,0),(-1,-1),'Helvetica'),

        ('FONTSIZE',(0,0),(-1,-1),10),

        ('TOPPADDING',(0,0),(-1,-1),15)

    ]))

    story.append(signature_table)

    story.append(Spacer(1,20))

    story.append(

        Paragraph(

            "<font size='8'>This is a computer generated statement and does not require a signature.</font>",

            styles["Normal"]

        )

    )

    # ======================================================
    # FOOTER
    # ======================================================

    def add_footer(canvas, doc):

        canvas.saveState()

        canvas.setFont("Helvetica",8)

        canvas.setFillColor(colors.grey)

        canvas.drawString(

            1.5*cm,

            1.2*cm,

            f"Generated on {datetime.now().strftime('%d-%b-%Y %H:%M')}"

        )

        canvas.drawRightString(

            A4[0]-1.5*cm,

            1.2*cm,

            f"Page {canvas.getPageNumber()}"

        )

        canvas.restoreState()

    # ======================================================
    # BUILD PDF
    # ======================================================

    doc.build(

        story,

        onFirstPage=add_footer,

        onLaterPages=add_footer

    )

    buffer.seek(0)

    return send_file(

        buffer,

        as_attachment=True,

        download_name=filename,

        mimetype="application/pdf"

    )
    
from io import BytesIO

from flask import send_file

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch

from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle
)

def generate_member_statement_pdf(
        member,
        from_date,
        to_date,
        statement,
        totals):

    buffer = BytesIO()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=20,
        leftMargin=20,
        topMargin=20,
        bottomMargin=20
    )

    styles = getSampleStyleSheet()

    elements = []

    title_style = styles["Heading1"]
    title_style.alignment = TA_CENTER

    elements.append(
        Paragraph(
            "MEMBER STATEMENT",
            title_style
        )
    )

    elements.append(Spacer(1, 0.25 * inch))

    elements.append(
        Paragraph(
            f"<b>Member No:</b> {member.member_no}",
            styles["Normal"]
        )
    )

    elements.append(
        Paragraph(
            f"<b>Name:</b> {member.name}",
            styles["Normal"]
        )
    )

    elements.append(
        Paragraph(
            f"<b>Statement Period:</b> "
            f"{from_date.strftime('%d-%b-%Y')} "
            f"to "
            f"{to_date.strftime('%d-%b-%Y')}",
            styles["Normal"]
        )
    )

    elements.append(Spacer(1, 0.25 * inch))

    data = [[
        "Date",
        "Deposit",
        "Interest",
        "Loan",
        "Savings",
        "Savings Bal",
        "Loan Bal"
    ]]

    for row in statement:

        data.append([

            row["date"].strftime("%d-%b-%Y"),

            f"{row['deposit']:,.2f}",

            f"{row['interest']:,.2f}",

            f"{row['loan']:,.2f}",

            f"{row['savings']:,.2f}",

            f"{row['saving_balance']:,.2f}"
                if row["saving_balance"] is not None
                else "",

            f"{row['loan_balance']:,.2f}"
                if row["loan_balance"] is not None
                else ""

        ])

    data.append([
        "",
        "",
        "",
        "",
        "",
        "",
        ""
    ])

    data.append([
        "TOTALS",
        f"{totals['deposit']:,.2f}",
        f"{totals['interest']:,.2f}",
        f"{totals['loan']:,.2f}",
        f"{totals['savings']:,.2f}",
        "",
        ""
    ])

    table = Table(data,repeatRows=1)

    table.setStyle(TableStyle([

        ("BACKGROUND",(0,0),(-1,0),colors.darkblue),

        ("TEXTCOLOR",(0,0),(-1,0),colors.white),

        ("GRID",(0,0),(-1,-1),0.5,colors.grey),

        ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),

        ("ALIGN",(1,1),(-1,-1),"RIGHT"),

        ("BOTTOMPADDING",(0,0),(-1,0),8),

    ]))

    elements.append(table)

    doc.build(elements)

    buffer.seek(0)

    return send_file(

        buffer,

        as_attachment=True,

        download_name=f"{member.member_no}_statement.pdf",

        mimetype="application/pdf"

    )
# ---------- Savings Statement (PDF) ----------
@admin_bp.route('/reports/savings-statement', methods=['GET'])
@login_required
def savings_statement_form():
    # Simple form UI (uses base.html styles)
    return render_template('admin/savings_statement_form.html')


@admin_bp.route('/reports/savings-statement/pdf', methods=['POST', 'GET'])
@login_required
def savings_statement_pdf():
    from sqlalchemy import and_
    from flask import current_app, send_file
    from io import BytesIO
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import cm
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import (SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer, Image )
    from reportlab.lib.enums import TA_LEFT, TA_RIGHT, TA_CENTER
    # --- Parameters
    member_no = (request.values.get('member_no') or '').strip()
    start_str = request.values.get('start_date')
    end_str = request.values.get('end_date')
    today = date.today()

    if not member_no:
        flash("Member number is required.", "warning")
        return redirect(url_for('admin.savings_statement_form'))
    start_date = datetime.strptime(start_str, "%Y-%m-%d").date() if start_str else date(today.year - 1, 1, 1)
    end_date = datetime.strptime(end_str, "%Y-%m-%d").date() if end_str else today

    member = Member.query.filter_by(member_no=member_no).first()
    if not member:
        flash(f"Member {member_no} not found.", "danger")
        return redirect(url_for('admin.savings_statement_form'))

    savings_acc = SaccoAccount.query.filter_by(member_no=member_no, account_type='SAVINGS').first()
    if not savings_acc:
        flash("Savings account not found.", "danger")
        return redirect(url_for('admin.savings_statement_form'))

    account_no = savings_acc.account_number
    # --- Opening balance before period
    txns_before = Transaction.query.filter(
        Transaction.account_no == account_no,
        Transaction.bank_txn_date < datetime.combine(start_date, datetime.min.time())
    ).all()

    opening_balance = Decimal('0.00')
    for t in txns_before:
        opening_balance += Decimal(t.credit_amount or 0) - Decimal(t.debit_amount or 0)

    # --- Period transactions
    txns = Transaction.query.filter(
        Transaction.account_no == account_no,
        and_(
            Transaction.bank_txn_date >= datetime.combine(start_date, datetime.min.time()),
            Transaction.bank_txn_date <= datetime.combine(end_date, datetime.max.time())   )
    ).order_by(Transaction.bank_txn_date.asc(), Transaction.id.asc()).all()

    rows = []
    run_bal = opening_balance
    total_debits = Decimal('0.00')
    total_credits = Decimal('0.00')

    def fmt(x): return f"{Decimal(x):,.2f}"
    def safe(s): return s or ""

    for t in txns:
        dr = Decimal(t.debit_amount or 0)
        cr = Decimal(t.credit_amount or 0)
        run_bal += cr - dr
        total_debits += dr
        total_credits += cr
        rows.append([
            t.bank_txn_date.strftime("%Y-%m-%d"),safe(t.narration),fmt(dr) if dr else "",fmt(cr) if cr else "",fmt(run_bal)
        ])

    closing_balance = opening_balance + total_credits - total_debits

    # --- PDF setup
    buffer = BytesIO()
    filename = f"SAVINGS_{member_no}_{start_date}_to_{end_date}.pdf"
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=1.5 * cm, rightMargin=1.5 * cm, topMargin=2 * cm, bottomMargin=2 * cm
    )

    styles = getSampleStyleSheet()
    header_style = ParagraphStyle("header", fontSize=14, leading=18, alignment=TA_LEFT, textColor=colors.HexColor("#002060"))
    sub_style = ParagraphStyle("sub", fontSize=10, textColor=colors.gray, spaceAfter=4)
    normal_style = styles["Normal"]

    story = []

    # --- Professional Header (Logo + Info)
    logo_path = current_app.root_path + "/static/img/logo.png"
    try:
        logo = Image(logo_path, width=3.0 * cm, height=3.0 * cm)
    except Exception:
        logo = Paragraph("<b>SACCO LOGO</b>", styles["Normal"])

    header_info = [
        [Paragraph("<b>PCEA CHAIRETE SACCO LTD</b>", ParagraphStyle(
            "sacco_name", fontSize=14, alignment=TA_LEFT, textColor=colors.HexColor("#002060"), leading=16
        ))],
        [Spacer(1, 1)],
        [Paragraph(f"<b>Member:</b> {member.name} ({member.member_no})", sub_style)],
        [Paragraph(f"<b>Account:</b> {account_no}", sub_style)],
        [Paragraph(f"<b>Period:</b> {start_date} to {end_date}", sub_style)],
    ]

    header_table = Table([[logo, Table(header_info, colWidths=[11 * cm])]],colWidths=[3 * cm, 12 * cm]    )
    header_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (1, 0), (1, -1), 'LEFT'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))
    story.append(header_table)
    story.append(Spacer(1, 8))

    # --- Divider line
    story.append(Table([[""]], colWidths=[20 * cm], style=[
        ('LINEBELOW', (0, 0), (-1, -1), 0.75, colors.HexColor("#004080"))    ]))
    story.append(Spacer(1, 5))

    # --- Section title
    story.append(Paragraph("<b>Member Savings Statement</b>", ParagraphStyle(
        "section_title", fontSize=12, leading=14, textColor=colors.HexColor("#002060"), alignment=TA_CENTER
    )))
    # --- Transaction table
    data = [["Date", "Narration", "Debit (KSh)", "Credit (KSh)", "Balance (KSh)"]]
    data.extend(rows if rows else [["", "No transactions in this period.", "", "", ""]])

    tx_table = Table(data, colWidths=[2.2 * cm, 9 * cm, 2.8 * cm, 2.8 * cm, 3 * cm], repeatRows=1)
    tx_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
        ('FONT', (0, 0), (-1, 0), 'Helvetica-Bold', 9),
        ('FONT', (0, 1), (-1, -1), 'Helvetica', 9),
        ('GRID', (0, 0), (-1, -1), 0.25, colors.grey),
        ('ALIGN', (2, 1), (-1, -1), 'RIGHT'),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.whitesmoke, colors.white])    ]))
    story.append(tx_table)
    story.append(Spacer(1, 20))
    # --- Signature section
    sig_data = [["Prepared By: ______________________", "Verified By: ______________________"]]
    sig_table = Table(sig_data, colWidths=[7 * cm, 7 * cm])
    sig_table.setStyle(TableStyle([
        ('FONT', (0, 0), (-1, -1), 'Helvetica', 10),
        ('TOPPADDING', (0, 0), (-1, -1), 15),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 15),    ]))
    story.append(sig_table)
    # --- Footer
    def add_footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.grey)
        canvas.drawRightString(A4[0]-1.5*cm, 1.2*cm,
            f"Generated on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | Page {canvas.getPageNumber()}")
        canvas.setFont("Helvetica-Bold", 40)
        canvas.setFillColorRGB(0.9, 0.9, 0.9)
        canvas.drawCentredString(A4[0]/2, A4[1]/2, "CONFIDENTIAL")
        canvas.restoreState()
    doc.build(story, onFirstPage=add_footer, onLaterPages=add_footer)
    buffer.seek(0)
    return send_file(buffer, as_attachment=True, download_name=filename, mimetype='application/pdf')


### LOAN PDF STATEMENT GENERATION

# ---------- Loan Statement (PDF) ----------
@admin_bp.route('/reports/loan-statement', methods=['GET'])
@login_required
def loan_statement_form():
    """Simple form to choose member and date range for loan statement"""
    return render_template('admin/loan_statement_form.html')


@admin_bp.route('/reports/loan-statement/pdf', methods=['POST', 'GET'])
@login_required
def loan_statement_pdf():
    """
    Generates a professional SACCO loan statement PDF with logo, schedule, and summary section.
    """
    from sacco_app.models import Member, Loan, LoanSchedule
    from flask import current_app, send_file
    from sqlalchemy import and_
    from decimal import Decimal
    from io import BytesIO
    from datetime import datetime, date
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import cm
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer, Image
    )
    from reportlab.lib.enums import TA_LEFT, TA_CENTER

    # --- Parameters
    member_no = (request.values.get('member_no') or '').strip()
    start_str = request.values.get('start_date')
    end_str = request.values.get('end_date')
    today = date.today()

    if not member_no:
        flash("Member number is required.", "warning")
        return redirect(url_for('admin.loan_statement_form'))

    start_date = datetime.strptime(start_str, "%Y-%m-%d").date() if start_str else date(today.year - 1, 1, 1)
    end_date = datetime.strptime(end_str, "%Y-%m-%d").date() if end_str else today

    member = Member.query.filter_by(member_no=member_no).first()
    if not member:
        flash(f"Member {member_no} not found.", "danger")
        return redirect(url_for('admin.loan_statement_form'))

    loan = Loan.query.filter(
        Loan.member_no == member_no,
        Loan.status.in_(["Active", "Disbursed", "Cleared"])
    ).order_by(Loan.disbursed_date.desc()).first()

    if not loan:
        flash("No loan found for this member.", "danger")
        return redirect(url_for('admin.loan_statement_form'))

    # --- Fetch loan schedules within range
    schedules = LoanSchedule.query.filter(
        and_(
            LoanSchedule.loan_no == loan.loan_no,
            LoanSchedule.due_date >= start_date,
            LoanSchedule.due_date <= end_date
        )
    ).order_by(LoanSchedule.installment_no.asc()).all()

    # --- Prepare PDF
    buffer = BytesIO()
    filename = f"LOAN_{loan.loan_no}_{start_date}_to_{end_date}.pdf"
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=1.5 * cm, rightMargin=1.5 * cm, topMargin=2 * cm, bottomMargin=2 * cm
    )

    styles = getSampleStyleSheet()
    header_style = ParagraphStyle("header", fontSize=14, leading=18, alignment=TA_LEFT, textColor=colors.HexColor("#002060"))
    sub_style = ParagraphStyle("sub", fontSize=10, textColor=colors.gray, spaceAfter=4)
    normal_style = styles["Normal"]

    story = []

    # --- Professional Header (same as savings statement)
    logo_path = current_app.root_path + "/static/img/logo.png"
    try:
        logo = Image(logo_path, width=3.0 * cm, height=3.0 * cm)
    except Exception:
        logo = Paragraph("<b>SACCO LOGO</b>", styles["Normal"])

    header_info = [
        [Paragraph("<b><u>PCEA CHAIRETE SACCO LTD</u></b>", ParagraphStyle(
            "sacco_name", fontSize=14, alignment=TA_LEFT, textColor=colors.HexColor("#002060"), leading=16
        ))],
        [Spacer(1, 3)],
        [Paragraph(f"<b>Member:</b> {member.name} ({member.member_no})", sub_style)],
        [Paragraph(f"<b>Loan No:</b> {loan.loan_no}", sub_style)],
        [Paragraph(f"<b>Disbursed:</b> {loan.disbursed_date.strftime('%Y-%m-%d')} | <b>Type:</b> {loan.loan_type.title()}", sub_style)],
        [Paragraph(f"<b>Period:</b> {start_date} to {end_date}", sub_style)],
    ]

    header_table = Table(
        [[logo, Table(header_info, colWidths=[11 * cm])]],
        colWidths=[3 * cm, 12 * cm]
    )
    header_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (1, 0), (1, -1), 'LEFT'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))
    story.append(header_table)
    story.append(Spacer(1, 8))

    # --- Divider line
    story.append(Table([[""]], colWidths=[17 * cm], style=[
        ('LINEBELOW', (0, 0), (-1, -1), 0.75, colors.HexColor("#004080"))
    ]))
    story.append(Spacer(1, 10))

    # --- Title
    story.append(Paragraph("<b>Loan Statement</b>", ParagraphStyle(
        "section_title", fontSize=12, leading=14, textColor=colors.HexColor("#002060"), alignment=TA_CENTER
    )))
    story.append(Spacer(1, 10))

    # --- Summary Section
    principal = Decimal(loan.loan_amount or 0)
    total_principal_paid = sum(Decimal(s.principal_paid or 0) for s in loan.schedules)
    total_interest_paid = sum(Decimal(s.interest_paid or 0) for s in loan.schedules)
    total_due = sum(Decimal(s.principal_due or 0) + Decimal(s.interest_due or 0) for s in loan.schedules)
    outstanding_balance = Decimal(loan.balance or 0)

    summary_data = [
        ["Principal Amount", f"KSh {principal:,.2f}"],
        ["Total Paid (Principal + Interest)", f"KSh {(total_principal_paid + total_interest_paid):,.2f}"],
        ["Outstanding Balance", f"KSh {outstanding_balance:,.2f}"],
    ]
    summary_table = Table(summary_data, colWidths=[8 * cm, 6 * cm])
    summary_table.setStyle(TableStyle([
        ('GRID', (0, 0), (-1, -1), 0.25, colors.grey),
        ('FONT', (0, 0), (-1, -1), 'Helvetica', 10),
        ('ALIGN', (1, 0), (-1, -1), 'RIGHT'),
        ('BACKGROUND', (0, 0), (-1, 0), colors.whitesmoke),
    ]))
    story.append(summary_table)
    story.append(Spacer(1, 12))

    # --- Schedule Table
    data = [["No", "Due Date", "Principal Due", "Interest Due", "Total Due", "Principal Paid", "Interest Paid", "Balance"]]

    if not schedules:
        data.append(["", "No installments in this period", "", "", "", "", "", ""])
    else:
        for s in schedules:
            total_due = Decimal(s.principal_due or 0) + Decimal(s.interest_due or 0)
            total_paid = Decimal(s.principal_paid or 0) + Decimal(s.interest_paid or 0)
            data.append([
                s.installment_no,
                s.due_date.strftime("%Y-%m-%d"),
                f"{Decimal(s.principal_due or 0):,.2f}",
                f"{Decimal(s.interest_due or 0):,.2f}",
                f"{total_due:,.2f}",
                f"{Decimal(s.principal_paid or 0):,.2f}",
                f"{Decimal(s.interest_paid or 0):,.2f}",
                f"{Decimal(s.principal_balance or 0):,.2f}"
            ])

    schedule_table = Table(data, colWidths=[1.2*cm, 2.5*cm, 2.6*cm, 2.6*cm, 2.6*cm, 2.6*cm, 2.6*cm, 2.8*cm], repeatRows=1)
    schedule_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
        ('FONT', (0, 0), (-1, 0), 'Helvetica-Bold', 9),
        ('FONT', (0, 1), (-1, -1), 'Helvetica', 9),
        ('GRID', (0, 0), (-1, -1), 0.25, colors.grey),
        ('ALIGN', (2, 1), (-1, -1), 'RIGHT'),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.whitesmoke, colors.white])
    ]))
    story.append(schedule_table)
    story.append(Spacer(1, 20))

    # --- Signature Section
    sig_data = [["Prepared By: ______________________", "Verified By: ______________________"]]
    sig_table = Table(sig_data, colWidths=[7 * cm, 7 * cm])
    sig_table.setStyle(TableStyle([
        ('FONT', (0, 0), (-1, -1), 'Helvetica', 10),
        ('TOPPADDING', (0, 0), (-1, -1), 15),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 15),
    ]))
    story.append(sig_table)

    # --- Footer
    def add_footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.grey)
        canvas.drawRightString(A4[0] - 1.5 * cm, 1.2 * cm,
                               f"Generated on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | Page {canvas.getPageNumber()}")
        canvas.setFont("Helvetica-Bold", 40)
        canvas.setFillColorRGB(0.9, 0.9, 0.9)
        canvas.drawCentredString(A4[0] / 2, A4[1] / 2, "CONFIDENTIAL")
        canvas.restoreState()

    doc.build(story, onFirstPage=add_footer, onLaterPages=add_footer)

    buffer.seek(0)
    return send_file(buffer, as_attachment=True, download_name=filename, mimetype='application/pdf')

@admin_bp.route('/search_member', methods=['GET'])
@login_required
def search_member():
    """
    Allows searching for a member by member number, name, ID, or phone.
    Returns JSON for AJAX or renders the search form page.
    """
    from sacco_app.models import Member
    from sqlalchemy import or_
    from flask import request, jsonify, render_template

    query = request.args.get('query', '').strip()

    # If AJAX search (query param provided)
    if query:
        results = Member.query.filter(
            or_(
                Member.member_no.ilike(f"%{query}%"),
                Member.name.ilike(f"%{query}%"),
                Member.id_no.ilike(f"%{query}%"),
                Member.phone.ilike(f"%{query}%")
            )
        ).limit(20).all()

        # ✅ Return JSON cleanly for AJAX
        return jsonify([
            {
                "member_no": m.member_no,
                "name": m.name,
                "id_no": m.id_no,
                "phone": m.phone,
            }
            for m in results
        ])

    # ✅ If no query param → render HTML page
    return render_template('admin/search_member.html')

@admin_bp.route('/member/<member_no>', methods=['GET'])
@login_required
def view_member(member_no):
    """
    Displays member profile details when clicked from search results.
    """
    from sacco_app.models import Member, SaccoAccount, Loan

    member = Member.query.filter_by(member_no=member_no).first()

    if not member:
        flash(f"Member {member_no} not found.", "danger")
        return redirect(url_for('admin.search_member'))

    # Get member's savings and loans
    savings = SaccoAccount.query.filter_by(member_no=member_no, account_type='SAVINGS').first()
    loans = Loan.query.filter_by(member_no=member_no).all()

    return render_template(
        'admin/view_member.html',
        member=member,
        savings=savings,
        loans=loans
    )

#excell reports

@admin_bp.route('/reports/member_loan_summary', methods=['GET'])
@login_required
def generate_member_loan_summary():
    """
    Generates an Excel report summarizing each member's savings, loan, and overdue dues.
    Overdue (loan dues) considers only unpaid principal and interest for schedules with due_date <= today.
    """
    from sacco_app.models import Member, SaccoAccount, Loan, LoanSchedule
    from decimal import Decimal
    from datetime import date
    import pandas as pd
    from io import BytesIO
    from flask import send_file

    today = date.today()
    report_rows = []

    members = Member.query.all()

    for member in members:
        # Savings balance
        savings_acc = SaccoAccount.query.filter_by(member_no=member.member_no, account_type='SAVINGS').first()
        savings_balance = savings_acc.balance if savings_acc else Decimal('0.00')

        # Most recent loan (adjust if you want to aggregate multiple loans)
        loan = Loan.query.filter_by(member_no=member.member_no).order_by(Loan.loan_no.desc()).first()
        if loan:
            original_loan_amount = loan.loan_amount or Decimal('0.00')
            loan_balance = loan.balance or Decimal('0.00')
        else:
            original_loan_amount = Decimal('0.00')
            loan_balance = Decimal('0.00')

        # Compute overdue amounts: sum unpaid principal & interest where due_date <= today
        overdue_principal = Decimal('0.00')
        overdue_interest = Decimal('0.00')

        if loan:
            overdue_schedules = LoanSchedule.query.filter(
                LoanSchedule.loan_no == loan.loan_no,
                LoanSchedule.due_date <= today
            ).all()

            for s in overdue_schedules:
                # outstanding portions (may be zero or positive)
                unpaid_principal = (s.principal_due or Decimal('0.00')) - (s.principal_paid or Decimal('0.00'))
                unpaid_interest = (s.interest_due or Decimal('0.00')) - (s.interest_paid or Decimal('0.00'))

                if unpaid_principal > 0:
                    overdue_principal += unpaid_principal
                if unpaid_interest > 0:
                    overdue_interest += unpaid_interest

        total_overdue = overdue_principal + overdue_interest

        report_rows.append({
            'Member No': member.member_no,
            'Member Name': member.name or '',
            'Savings Balance': float(savings_balance),
            'Original Loan Amount': float(original_loan_amount),
            'Loan Balance': float(loan_balance),
            'Overdue Principal': float(overdue_principal),
            'Overdue Interest': float(overdue_interest),
            'Total Overdue (Dues)': float(total_overdue)
        })

    # Create DataFrame
    df = pd.DataFrame(report_rows, columns=[
        'Member No', 'Member Name', 'Savings Balance', 'Original Loan Amount',
        'Loan Balance', 'Overdue Principal', 'Overdue Interest', 'Total Overdue (Dues)'
    ])

    # Write to Excel in-memory
    output = BytesIO()
    with pd.ExcelWriter(output, engine='xlsxwriter') as writer:
        df.to_excel(writer, sheet_name='Member Loan Summary', index=False)
        ws = writer.sheets['Member Loan Summary']
        ws.autofilter(0, 0, len(df), len(df.columns) - 1)
        # set column widths nicely
        ws.set_column(0, 1, 20)  # Member No, Member Name
        ws.set_column(2, 4, 18)  # Balances and amounts
        ws.set_column(5, 7, 18)  # Overdue columns

    output.seek(0)

    return send_file(
        output,
        as_attachment=True,
        download_name='member_loan_summary.xlsx',
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )


#report for guarantors

@admin_bp.route('/reports/guarantor_report', methods=['GET'])
@login_required
def generate_guarantor_report():
    """
    Generates an Excel report showing all guarantors for each active or disbursed loan.
    Includes borrower info, guarantor info, and guaranteed amounts.
    """
    from sacco_app.models import Member, Loan, LoanGuarantor, SaccoAccount
    from decimal import Decimal
    import pandas as pd
    from io import BytesIO
    from flask import send_file

    report_data = []

    # Fetch all loans that have guarantors
    loans = Loan.query.all()

    for loan in loans:
        borrower = Member.query.filter_by(member_no=loan.member_no).first()
        borrower_name = borrower.name if borrower else "Unknown Member"

        # Loan balance
        loan_balance = loan.balance or Decimal('0.00')

        # Get all guarantors for this loan
        guarantors = LoanGuarantor.query.filter_by(loan_no=loan.loan_no).all()

        for g in guarantors:
            guarantor_member = Member.query.filter_by(member_no=g.guarantor_no).first()
            guarantor_name = guarantor_member.name if guarantor_member else "Unknown Guarantor"

            # Guarantor savings balance
            savings_acc = SaccoAccount.query.filter_by(
                member_no=g.member_no, account_type='SAVINGS'
            ).first()
            guarantor_savings = savings_acc.balance if savings_acc else Decimal('0.00')

            report_data.append({
                "Loan No": loan.loan_no,
                "Borrower No": loan.member_no,
                "Borrower Name": borrower_name,
                "Loan Amount": float(loan.loan_amount),
                "Loan Balance": float(loan_balance),
                "Guarantor No": g.guarantor_no,
                "Guarantor Name": guarantor_name,
                "Amount Guaranteed": float(g.amount_guaranteed),
                "Guarantor Savings": float(guarantor_savings),
            })

    # --- Create DataFrame
    df = pd.DataFrame(report_data, columns=[
        "Loan No", "Borrower No", "Borrower Name", "Loan Amount", "Loan Balance",
        "Guarantor No", "Guarantor Name", "Amount Guaranteed", "Guarantor Savings"
    ])

    # --- Create Excel file
    output = BytesIO()
    with pd.ExcelWriter(output, engine='xlsxwriter') as writer:
        df.to_excel(writer, sheet_name='Guarantor Report', index=False)
        ws = writer.sheets['Guarantor Report']
        ws.autofilter(0, 0, len(df), len(df.columns) - 1)
        ws.set_column(0, len(df.columns) - 1, 20)

    output.seek(0)

    return send_file(
        output,
        as_attachment=True,
        download_name='guarantor_report.xlsx',
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )


#pay loan from savings

@admin_bp.route('/api/member_loan_info', methods=['GET'])
@login_required
def get_member_loan_info():
    """
    Returns member name, savings balance, and active loan info for use in AJAX lookups.
    """
    from sacco_app.models import Member, SaccoAccount, Loan, LoanSchedule
    from decimal import Decimal
    from datetime import date
    from flask import jsonify, request

    member_no = request.args.get('member_no', '').strip()
    if not member_no:
        return jsonify({"error": "Missing member number"}), 400

    member = Member.query.filter_by(member_no=member_no).first()
    if not member:
        return jsonify({"error": "Member not found"}), 404

    savings_acc = SaccoAccount.query.filter_by(member_no=member_no, account_type='SAVINGS').first()
    savings_balance = float(savings_acc.balance) if savings_acc else 0.00

    loan = Loan.query.filter_by(member_no=member_no, status='Active').first()
    if not loan:
        return jsonify({
            "member_name": member.name,
            "savings_balance": savings_balance,
            "loan_balance": 0.00,
            "amount_due": 0.00
        })

    # Get total amount due (principal + interest due on or before today)
    from sqlalchemy import func
    total_due = db.session.query(
        func.sum((LoanSchedule.principal_due - LoanSchedule.principal_paid) +
                 (LoanSchedule.interest_due - LoanSchedule.interest_paid))
    ).filter(
        LoanSchedule.loan_no == loan.loan_no,
        LoanSchedule.due_date <= date.today()
    ).scalar() or Decimal('0.00')

    return jsonify({
        "member_name": member.name,
        "savings_balance": float(savings_balance),
        "loan_balance": float(loan.balance or 0),
        "amount_due": float(total_due)
    })

@admin_bp.route('/loans/repay_from_savings', methods=['GET', 'POST'])
@login_required
def repay_loan_from_savings():
    """
    Repay loan using member savings.
    Pays:
    1. All interest (oldest first)
    2. All principal (oldest first)
    3. Future schedules if excess exists
    """

    from sacco_app.models import Member, Loan, LoanSchedule, SaccoAccount, Transaction
    from decimal import Decimal
    from datetime import datetime
    import uuid

    # ✅ GET → show page only
    if request.method == 'GET':
        return render_template('admin/repay_loan_from_savings.html')

    # 🔥 POST → process repayment
    member_no = request.form.get('member_no', '').strip()
    amount = Decimal(request.form.get('amount', '0'))
    narration = request.form.get('narration') or "Loan repayment from savings"
    txn_date = datetime.now()

    if not member_no or amount <= 0:
        flash("Invalid input.", "danger")
        return redirect(url_for('admin.repay_loan_from_savings'))

    member = Member.query.filter_by(member_no=member_no).first()
    if not member:
        flash(f"Member {member_no} not found.", "danger")
        return redirect(url_for('admin.repay_loan_from_savings'))

    savings_acc = SaccoAccount.query.filter_by(member_no=member_no, account_type='SAVINGS').first()
    if not savings_acc:
        flash("Member has no savings account.", "danger")
        return redirect(url_for('admin.repay_loan_from_savings'))

    if savings_acc.balance < amount:
        flash("Insufficient savings balance.", "danger")
        return redirect(url_for('admin.repay_loan_from_savings'))

    loan = Loan.query.filter_by(member_no=member_no, status='Active').first()
    if not loan:
        flash("No active loan found.", "danger")
        return redirect(url_for('admin.repay_loan_from_savings'))

    # 🔥 GL Accounts
    loan_principal_acc = SaccoAccount.query.filter_by(member_no=member_no, account_type='LOAN').first()
    loan_control_acc = SaccoAccount.query.filter_by(account_number='M000GL_LOAN').first()
    interest_control_acc = SaccoAccount.query.filter_by(account_number='M000GL_LN_INT').first()
    interest_income_acc = SaccoAccount.query.filter_by(member_no=member_no, account_type='INTEREST').first()
    savings_control_acc = SaccoAccount.query.filter_by(account_number='M000GL_SAVINGS').first()

    if not all([loan_principal_acc, interest_income_acc, savings_control_acc, loan_control_acc]):
        flash("Missing required GL accounts.", "danger")
        return redirect(url_for('admin.repay_loan_from_savings'))

    # 🔥 Get ALL unpaid schedules
    schedules = LoanSchedule.query.filter(
        LoanSchedule.loan_no == loan.loan_no,
        LoanSchedule.status != 'PAID'
    ).order_by(LoanSchedule.due_date).all()

    if not schedules:
        flash("No unpaid schedules found.", "warning")
        return redirect(url_for('admin.repay_loan_from_savings'))

    remaining = amount
    txn_ref = f"TXN{uuid.uuid4().hex[:10].upper()}"
    transactions = []

    # ===============================
    # 1️⃣ Deduct savings
    # ===============================
    savings_acc.balance -= amount

    transactions.append(Transaction(
        txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
        member_no=member_no,
        account_no=savings_acc.account_number,
        gl_account='SAVINGS',
        tran_type='LIABILITY',
        debit_amount=amount,
        credit_amount=Decimal('0'),
        reference=txn_ref,
        narration=narration,
        bank_txn_date=txn_date,
        posted_by=current_user.username,
        running_balance=savings_acc.balance
    ))

    # Savings control
    savings_control_acc.balance -= amount

    transactions.append(Transaction(
        txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
        member_no='M000GL',
        account_no=savings_control_acc.account_number,
        gl_account='SAVINGS_CONTROL',
        tran_type='LIABILITY',
        debit_amount=Decimal('0'),
        credit_amount=amount,
        reference=txn_ref,
        narration=narration,
        bank_txn_date=txn_date,
        posted_by=current_user.username,
        running_balance=savings_control_acc.balance
    ))

    # ===============================
    # 🔥 LOOP ALL SCHEDULES
    # ===============================
    

            # ------------------------------------------
            # PAY INTEREST FIRST
            # ------------------------------------------

    today = date.today()
    for sched in schedules:

        if remaining <= 0:
            break

        # --- Interest first
        interest_due = Decimal('0')

        if sched.due_date and sched.due_date <= today:
            interest_due = (
                Decimal(sched.interest_due)
                - Decimal(sched.interest_paid)
            )
        if interest_due > 0:
            pay_interest = min(remaining, interest_due)
            remaining -= pay_interest
            sched.interest_paid += pay_interest

            interest_income_acc.balance += pay_interest
            interest_control_acc.balance += pay_interest

            transactions.append(Transaction(
                txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
                member_no='M000GL',
                account_no=interest_control_acc.account_number,
                gl_account='LOAN_INTEREST_CONTROL',
                tran_type='INCOME',
                debit_amount=pay_interest,
                credit_amount=Decimal('0'),
                reference=txn_ref,
                narration="Interest repayment",
                bank_txn_date=txn_date,
                posted_by=current_user.username,
                running_balance=interest_control_acc.balance
            ))


        # --- Principal next
        principal_due = sched.principal_due - sched.principal_paid

        if principal_due > 0 and remaining > 0:
            pay_principal = min(remaining, principal_due)
            remaining -= pay_principal
            sched.principal_paid += pay_principal

            loan.balance -= pay_principal
            loan_principal_acc.balance -= pay_principal
            loan_control_acc.balance -= pay_principal

            transactions.append(Transaction(
                txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
                member_no=member_no,
                account_no=loan_principal_acc.account_number,
                gl_account='MEMBER_LOAN',
                tran_type='ASSET',
                debit_amount=pay_principal,
                credit_amount=Decimal('0'),
                reference=txn_ref,
                narration="Principal repayment",
                bank_txn_date=txn_date,
                posted_by=current_user.username,
                running_balance=loan_principal_acc.balance
            ))
                                   

        # --- Mark schedule paid
        if sched.principal_paid >= sched.principal_due and sched.interest_paid >= sched.interest_due:
            sched.status = 'PAID'

    # ===============================
    # 🔥 SAVE
    # ===============================
    db.session.add_all(transactions)
    db.session.commit()

    flash(f"Loan repayment of KSh {amount} processed successfully.", "success")
    return redirect(url_for('admin.repay_loan_from_savings'))
    
##pay loan from guarantor
@admin_bp.route('/loans/repay_from_guarantor_savings', methods=['GET', 'POST'])
@login_required
def repay_from_guarantor_savings():
    """
    Recover a defaulter loan using guarantor savings.

    Payment order:
    1. Oldest unpaid interest first
    2. Oldest unpaid principal next
    3. Marks schedules PAID when fully cleared
    """

    from sacco_app import db
    from sacco_app.models import (
        Member,
        Loan,
        LoanSchedule,
        SaccoAccount,
        Transaction,
        LoanGuarantor
    )

    from decimal import Decimal, InvalidOperation
    from datetime import datetime
    import uuid

    if request.method == 'GET':
        return render_template('admin/repay_from_guarantor.html')

    # ==================================================
    # RECEIVE FORM DATA
    # ==================================================
    defaulter_no = (request.form.get('member_no') or '').strip()
    guarantor_no = (request.form.get('guarantor_no') or '').strip()
    narration = (
        request.form.get('narration')
        or f"Loan recovery from guarantor {guarantor_no}"
    )

    try:
        amount = Decimal(request.form.get('amount', '0'))
    except InvalidOperation:
        amount = Decimal('0')

    if not defaulter_no or not guarantor_no or amount <= 0:
        flash("Invalid input supplied.", "danger")
        return redirect(request.url)

    # ==================================================
    # VALIDATE LOAN DEFAULTER
    # ==================================================
    defaulter = Member.query.filter_by(member_no=defaulter_no).first()

    if not defaulter:
        flash("Defaulter member not found.", "danger")
        return redirect(request.url)

    loan = Loan.query.filter_by(
        member_no=defaulter_no,
        status='Active'
    ).first()

    if not loan:
        flash("No active loan found for this member.", "danger")
        return redirect(request.url)

    # ==================================================
    # VALIDATE GUARANTOR
    # ==================================================
    guarantor = Member.query.filter_by(member_no=guarantor_no).first()

    if not guarantor:
        flash("Guarantor member not found.", "danger")
        return redirect(request.url)

    guarantee = LoanGuarantor.query.filter_by(
        loan_no=loan.loan_no,
        guarantor_no=guarantor_no
    ).first()

    if not guarantee:
        flash("Selected member is not a guarantor for this loan.", "danger")
        return redirect(request.url)

    # ==================================================
    # GET REQUIRED ACCOUNTS
    # ==================================================

    # Guarantor savings account
    guarantor_savings = SaccoAccount.query.filter_by(
        member_no=guarantor_no,
        account_type='SAVINGS'
    ).first()

    # Savings control GL
    savings_control = SaccoAccount.query.filter_by(
        account_number='M000GL_SAVINGS'
    ).first()

    # Defaulter loan account
    loan_principal_acc = SaccoAccount.query.filter_by(
        member_no=defaulter_no,
        account_type='LOAN'
    ).first()

    # Loan control GL
    loan_control = SaccoAccount.query.filter_by(
        account_number='M000GL_LOAN'
    ).first()

    # Member interest account
    interest_income_acc = SaccoAccount.query.filter_by(
        member_no=defaulter_no,
        account_type='INTEREST'
    ).first()

    # Interest control GL
    interest_control = SaccoAccount.query.filter_by(
        account_number='M000GL_LN_INT'
    ).first()

    if not guarantor_savings:
        flash("Guarantor has no savings account.", "danger")
        return redirect(request.url)

    if guarantor_savings.balance < amount:
        flash("Insufficient guarantor savings balance.", "danger")
        return redirect(request.url)

    if not all([
        savings_control,
        loan_principal_acc,
        loan_control,
        interest_income_acc,
        interest_control
    ]):
        flash("Missing one or more required GL accounts.", "danger")
        return redirect(request.url)

    # ==================================================
    # GET UNPAID SCHEDULES
    # ==================================================
    schedules = LoanSchedule.query.filter(
        LoanSchedule.loan_no == loan.loan_no,
        LoanSchedule.status != 'PAID'
    ).order_by(LoanSchedule.due_date).all()

    if not schedules:
        flash("No unpaid schedules found.", "warning")
        return redirect(request.url)

    # ==================================================
    # START PROCESSING
    # ==================================================
    txn_ref = f"TXN{uuid.uuid4().hex[:10].upper()}"
    txn_date = datetime.now()
    transactions = []
    remaining = amount

    try:

        # ==============================================
        # 1. DEDUCT GUARANTOR SAVINGS
        # ==============================================
        guarantor_savings.balance -= amount

        transactions.append(Transaction(
            txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
            member_no=guarantor_no,
            account_no=guarantor_savings.account_number,
            gl_account='SAVINGS',
            tran_type='LIABILITY',
            debit_amount=amount,
            credit_amount=Decimal('0'),
            reference=txn_ref,
            narration=f"Loan recovery for {defaulter_no}",
            bank_txn_date=txn_date,
            posted_by=current_user.username,
            running_balance=guarantor_savings.balance
        ))

        # ==============================================
        # 2. SAVINGS CONTROL
        # ==============================================
        savings_control.balance -= amount

        transactions.append(Transaction(
            txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
            member_no='M000GL',
            account_no=savings_control.account_number,
            gl_account='SAVINGS_CONTROL',
            tran_type='LIABILITY',
            debit_amount=Decimal('0'),
            credit_amount=amount,
            reference=txn_ref,
            narration=f"Guarantor loan recovery {guarantor_no}",
            bank_txn_date=txn_date,
            posted_by=current_user.username,
            running_balance=savings_control.balance
        ))

        # ==============================================
        # 3. APPLY TO LOAN SCHEDULES
        # ==============================================
        today = date.today()

        for sched in schedules:

            if remaining <= 0:
                break

            # ------------------------------------------
            # PAY INTEREST FIRST
            # ------------------------------------------
            interest_due = Decimal('0')

            if sched.due_date and sched.due_date <= today:
                interest_due = (
                    Decimal(sched.interest_due)
                    - Decimal(sched.interest_paid)
                )

            if interest_due > 0 and remaining > 0:

                pay_interest = min(remaining, interest_due)

                sched.interest_paid += pay_interest
                remaining -= pay_interest
                interest_control.balance += amount

                transactions.append(Transaction(
                    txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
                    member_no='M000GL',
                    account_no=interest_control.account_number,
                    gl_account='LOAN_INTEREST_CONTROL',
                    tran_type='INCOME',
                    debit_amount=Decimal('0'),
                    credit_amount=pay_interest,
                    reference=txn_ref,
                    narration=f"Interest paid by guarantor{guarantor_no}",
                    bank_txn_date=txn_date,
                    posted_by=current_user.username,
                    running_balance=interest_control.balance
                ))

            # ------------------------------------------
            # PAY PRINCIPAL NEXT
            # ------------------------------------------
            principal_due = (
                Decimal(sched.principal_due)
                - Decimal(sched.principal_paid)
            )

            if principal_due > 0 and remaining > 0:

                pay_principal = min(remaining, principal_due)

                sched.principal_paid += pay_principal
                remaining -= pay_principal

                loan.balance -= pay_principal
                loan_principal_acc.balance -= pay_principal

                transactions.append(Transaction(
                    txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
                    member_no=defaulter_no,
                    account_no=loan_principal_acc.account_number,
                    gl_account='MEMBER_LOAN',
                    tran_type='ASSET',
                    debit_amount=pay_principal,
                    credit_amount=Decimal('0'),
                    reference=txn_ref,
                    narration=f"Principal paid by guarantor{guarantor_no}",
                    bank_txn_date=txn_date,
                    posted_by=current_user.username,
                    running_balance=loan_principal_acc.balance
                ))


            # LOAN control
            loan_control.balance -= pay_principal

            transactions.append(Transaction(
                txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
                member_no='M000GL',
                account_no=loan_control.account_number,
                gl_account='LOAN_CONTROL',
                tran_type='ASSET',
                debit_amount=Decimal('0'),
                credit_amount=pay_principal,
                reference=txn_ref,
                narration=f"Principal paid by guarantor{guarantor_no}",
                bank_txn_date=txn_date,
                posted_by=current_user.username,
                running_balance=loan_control.balance
            ))


            # ------------------------------------------
            # MARK SCHEDULE PAID
            # ------------------------------------------
            if (
                Decimal(sched.principal_paid) >= Decimal(sched.principal_due)
                and
                Decimal(sched.interest_paid) >= Decimal(sched.interest_due)
            ):
                sched.status = 'PAID'

        # ==============================================
        # CLOSE LOAN IF FULLY CLEARED
        # ==============================================
        if loan.balance <= 0:
            loan.balance = Decimal('0')
            loan.status = 'PAID'

        # ==============================================
        # SAVE ALL
        # ==============================================
        db.session.add_all(transactions)
        db.session.commit()

        recovered = amount - remaining

        flash(
            f"KSh {recovered:,.2f} recovered from guarantor savings successfully.",
            "success"
        )

    except Exception as e:
        db.session.rollback()
        flash(f"Processing failed: {str(e)}", "danger")

    return redirect(request.url)


@admin_bp.route('/transactions/reverse', methods=['GET', 'POST'])
@login_required
def reverse_transaction():
    """
    Allows authorized users to reverse a transaction by reference.
    It posts exact opposite entries for the same accounts and updates balances.
    """
    from sacco_app.models import Transaction, SaccoAccount
    from decimal import Decimal
    from datetime import datetime
    import uuid

    if request.method == 'POST':
        ref_no = request.form.get('reference').strip()
        reason = request.form.get('reason', '').strip()

        if not ref_no:
            flash("Reference number is required.", "danger")
            return redirect(url_for('admin.reverse_transaction'))

        # Find transactions with this reference
        original_txns = Transaction.query.filter_by(reference=ref_no).all()

        if not original_txns:
            flash(f"No unreversed transactions found with reference {ref_no}.", "warning")
            return redirect(url_for('admin.reverse_transaction'))

        reversal_ref = f"REV{uuid.uuid4().hex[:10].upper()}"
        reversal_txns = []

        for txn in original_txns:
            # Fetch account
            acc = SaccoAccount.query.filter_by(account_number=txn.account_no).first()
            if not acc:
                continue

            # Reverse the amounts
            debit = txn.credit_amount
            credit = txn.debit_amount

            # Update account running balance
            if debit > 0:
                acc.balance -= debit
            if credit > 0:
                acc.balance += credit

            # Create reversal transaction
            rev = Transaction(
                txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
                member_no=txn.member_no,
                account_no=txn.account_no,
                gl_account=txn.gl_account,
                tran_type=txn.tran_type,
                debit_amount=debit,
                credit_amount=credit,
                reference=reversal_ref,
                narration=f"Reversal-{reason}",
                bank_txn_date=datetime.now(),
                posted_by=current_user.username,
                running_balance=acc.balance,
                created_at=datetime.now()
            )
            reversal_txns.append(rev)


        db.session.add_all(reversal_txns)
        db.session.commit()

        flash(f"Transactions reversed successfully. Reversal Ref: {reversal_ref}", "success")
        return redirect(url_for('admin.reverse_transaction'))

    return render_template('admin/reverse_transaction.html')

## generate trial balance and balance sheet
@admin_bp.route('/reports/trial_balance', methods=['GET'])
@login_required
def trial_balance():
    """Generate Trial Balance from GL account balances."""

    from sacco_app.models import SaccoAccount
    from decimal import Decimal

    accounts = SaccoAccount.query.all()

    trial_data = []
    total_debit = Decimal('0.00')
    total_credit = Decimal('0.00')

    for acc in accounts:
        debit = Decimal("0.00")
        credit = Decimal("0.00")

        # Normal accounting treatment
        if acc.account_type in ["ASSET", "EXPENSE"]:
            if acc.balance >= 0:
                debit = acc.balance
            else:
                credit = abs(acc.balance)

        elif acc.account_type in ["LIABILITY", "EQUITY", "INCOME"]:
            if acc.balance >= 0:
                credit = acc.balance
            else:
                debit = abs(acc.balance)

        trial_data.append({
            "account_no": acc.account_number,
            "account_type": acc.account_type,
            "debit": float(debit),
            "credit": float(credit)
        })

        total_debit += debit
        total_credit += credit

    return render_template(
        "admin/trial_balance.html",
        data=trial_data,
        total_debit=float(total_debit),
        total_credit=float(total_credit)
    )


## balance sheet route

@admin_bp.route('/reports/balance_sheet', methods=['GET'])
@login_required
def balance_sheet():
    """Generate Balance Sheet."""

    from sacco_app.models import SaccoAccount
    from decimal import Decimal

    accounts = SaccoAccount.query.all()

    assets = []
    liabilities = []
    equity = []

    total_assets = Decimal('0.00')
    total_liabilities = Decimal('0.00')
    total_equity = Decimal('0.00')

    for acc in accounts:
        if acc.account_type == "ASSET":
            assets.append(acc)
            total_assets += acc.balance

        elif acc.account_type == "LIABILITY":
            liabilities.append(acc)
            total_liabilities += acc.balance

        elif acc.account_type in ["EQUITY", "INCOME"]:  
            equity.append(acc)
            total_equity += acc.balance

    # EQUITY adjustment: equity = income + capital - expenses are already included
    return render_template(
        "admin/balance_sheet.html",
        assets=assets, liabilities=liabilities, equity=equity,
        total_assets=float(total_assets),
        total_liabilities=float(total_liabilities),
        total_equity=float(total_equity),
        total_side=float(total_liabilities + total_equity)
    )

## income and expenditure account

@admin_bp.route('/reports/income_statement', methods=['GET'])
@login_required
def income_statement():
    """
    Generates SACCO Income Statement: Income - Expenses.
    """
    from sacco_app.models import SaccoAccount
    from decimal import Decimal

    income_accounts = SaccoAccount.query.filter_by(account_type='INCOME').all()
    expense_accounts = SaccoAccount.query.filter_by(account_type='EXPENSE').all()

    total_income = sum([acc.balance for acc in income_accounts])
    total_expenses = sum([acc.balance for acc in expense_accounts])

    net_income = total_income - total_expenses

    return render_template(
        "admin/income_statement.html",
        income_accounts=income_accounts,
        expense_accounts=expense_accounts,
        total_income=total_income,
        total_expenses=total_expenses,
        net_income=net_income
    )


### cash Flow 

@admin_bp.route('/reports/cashflow_statement', methods=['GET'])
@login_required
def cashflow_statement():
    """
    Generates simplified SACCO Cash Flow Statement using indirect method.
    """
    from sacco_app.models import SaccoAccount, Transaction
    from decimal import Decimal

    # 1️⃣ Get Net Income from P&L (Income - Expenses)
    income_accounts = SaccoAccount.query.filter_by(account_type='INCOME').all()
    expense_accounts = SaccoAccount.query.filter_by(account_type='EXPENSE').all()

    net_income = sum([acc.balance for acc in income_accounts]) - \
                 sum([acc.balance for acc in expense_accounts])

    # 2️⃣ Change in Working Capital (Assets & Liabilities except cash)
    asset_accounts = SaccoAccount.query.filter_by(account_type='ASSET').all()
    liability_accounts = SaccoAccount.query.filter_by(account_type='LIABILITY').all()

    working_capital_change = sum([acc.balance for acc in liability_accounts]) - \
                             sum([acc.balance for acc in asset_accounts])

    # 3️⃣ Investing = Loans disbursed (negative) and investments posted
    investing_accounts = SaccoAccount.query.filter(
        SaccoAccount.account_number.like('M000GL_INVEST%')
    ).all()

    investing_cashflow = sum([acc.balance for acc in investing_accounts])

    # 4️⃣ Financing = Savings deposits (positive) - withdrawals (negative)
    savings_control = SaccoAccount.query.filter_by(account_number='M000GL_SAVINGS').first()
    financing_cashflow = savings_control.balance if savings_control else 0

    # 5️⃣ Total Cash Flow
    net_cashflow = net_income + working_capital_change + investing_cashflow + financing_cashflow

    # 6️⃣ Ending cash balance
    cash_account = SaccoAccount.query.filter_by(account_number='M000GL_CASH').first()
    ending_cash = cash_account.balance if cash_account else Decimal('0.00')

    return render_template(
        "admin/cashflow_statement.html",
        net_income=net_income,
        working_capital_change=working_capital_change,
        investing_cashflow=investing_cashflow,
        financing_cashflow=financing_cashflow,
        net_cashflow=net_cashflow,
        ending_cash=ending_cash
    )


## GL-Reports

@admin_bp.route('/reports/gl', methods=['GET', 'POST'])
@login_required
def gl_report():
    """
    Generates GL Drill-down report for any SaccoAccount.
    """
    from sacco_app.models import SaccoAccount, Transaction

    accounts = SaccoAccount.query.all()
    transactions = []
    selected_acc = None

    if request.method == 'POST':
        acc_no = request.form.get('account_no')
        selected_acc = SaccoAccount.query.filter_by(account_number=acc_no).first()

        transactions = Transaction.query.filter_by(account_no=acc_no)\
                                        .order_by(Transaction.created_at)\
                                        .all()

    return render_template(
        "admin/gl_report.html",
        accounts=accounts,
        selected_acc=selected_acc,
        transactions=transactions
    )


#### auditing

@admin_bp.route('/audit-logs')
@login_required
def audit_logs():
    logs = AuditLog.query.order_by(AuditLog.timestamp.desc()).limit(500).all()
    return render_template("admin/audit_logs.html", logs=logs)


from openpyxl import Workbook
from flask import send_file
import io

@admin_bp.route('/export_audit_logs')
@login_required
def export_audit_logs():
    logs = AuditLog.query.order_by(AuditLog.timestamp.desc()).all()

    wb = Workbook()
    ws = wb.active
    ws.title = "Audit Logs"

    # Headers
    ws.append(["User", "Action", "Details", "IP Address", "Timestamp"])

    # Data rows
    for log in logs:
        ws.append([
            log.user.username if log.user else "SYSTEM",
            log.action,
            log.details,
            log.ip_address,
            log.timestamp.strftime("%Y-%m-%d %H:%M:%S")
        ])

    # Save to memory
    stream = io.BytesIO()
    wb.save(stream)
    stream.seek(0)

    return send_file(
        stream,
        as_attachment=True,
        download_name="audit_logs.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


##loan statement view_member
@admin_bp.route('/reports/loan-statement2', methods=['GET'])
@login_required
def loan_statement_form_view():
    """Simple form to choose member and date range for loan statement"""
    return render_template('admin/loan_statement_form_view.html')

@admin_bp.route('/reports/loan-statement2', methods=['GET', 'POST'])
@login_required
def loan_statement_view2():
    statement = None
    member_no = None

    if request.method == 'POST':
        member_no = request.form.get('member_no')

        sql = text("""
                            SELECT
                    t.account_no,
                    t.bank_txn_date,
                    t.narration,

                    -- interest paid (display only)
                    CASE 
                        WHEN t.gl_account = 'MEMBER_INTEREST'
                        THEN t.debit_amount ELSE 0
                    END AS interest_paid,

                    -- principal paid (EXCLUDE disbursement)
                    CASE 
                        WHEN t.gl_account = 'MEMBER_LOAN'
                         AND COALESCE(t.credit_amount, 0) = 0   -- repayment only
                        THEN t.debit_amount ELSE 0
                    END AS principal_paid,

                    -- loan balance (already maintained by system)
                    CASE
                        WHEN t.gl_account = 'MEMBER_LOAN'
                        THEN t.running_balance
                        ELSE NULL
                    END AS loan_balance

                FROM transactions t
                WHERE t.member_no  =:member_no
                  AND t.gl_account IN ('MEMBER_LOAN', 'MEMBER_INTEREST')
                ORDER BY created_at, t.bank_txn_date, t.id asc;
        """)

        statement = db.session.execute(
            sql, {"member_no": member_no}
        ).fetchall()

    return render_template(
        'admin/loan_statement_form_view.html',
        statement=statement,
        member_no=member_no
    )


####### view loan schedules

@admin_bp.route('/loans/member-schedules')
@login_required
def view_member_loan_schedules():
    return render_template('admin/view_member_loan_schedules.html')
    
@admin_bp.route('/loans/member-schedules/<member_no>')
@login_required
def fetch_member_loan_schedules(member_no):
    from sacco_app.models import Loan, LoanSchedule

    loans = Loan.query.filter_by(member_no=member_no).all()
    if not loans:
        return jsonify({"error": "No loans found for this member"})

    rows = []
    for loan in loans:
        schedules = LoanSchedule.query.filter_by(
            loan_no=loan.loan_no
        ).order_by(LoanSchedule.installment_no).all()

        for s in schedules:
            rows.append({
                "loan_no": loan.loan_no,
                "installment_no": s.installment_no,
                "due_date": s.due_date.strftime('%Y-%m-%d'),
                "principal_due": float(s.principal_due),
                "principal_paid": float(s.principal_paid),
                "interest_due": float(s.interest_due),
                "interest_paid": float(s.interest_paid),
                "status": s.status
            })

    return jsonify({"schedules": rows})


# ============================================================
# CONVET BANK PDF TO EXCEL
# ============================================================

import os
import re
import uuid
from datetime import datetime
from collections import defaultdict

import pdfplumber
import pandas as pd

from flask import (
    request,
    redirect,
    url_for,
    render_template,
    flash,
    send_file,
    current_app
)

from flask_login import login_required
from werkzeug.utils import secure_filename

from rapidfuzz import process, fuzz

from sacco_app.extensions import db


# ============================================================
# UPLOAD PDF
# ============================================================

@admin_bp.route("/bank-pdf", methods=["GET"])
@login_required
def bank_pdf_form():
    return render_template("admin/bank_pdf_upload.html")


@admin_bp.route("/bank-pdf/upload", methods=["POST"])
@login_required
def bank_pdf_upload():

    if "pdf_file" not in request.files:
        flash("No file selected", "danger")
        return redirect(url_for("admin.bank_pdf_form"))

    pdf_file = request.files["pdf_file"]

    if pdf_file.filename == "":
        flash("No file selected", "danger")
        return redirect(url_for("admin.bank_pdf_form"))

    if not pdf_file.filename.lower().endswith(".pdf"):
        flash("Only PDF files are allowed", "danger")
        return redirect(url_for("admin.bank_pdf_form"))

    original_name = secure_filename(pdf_file.filename)
    unique_id = uuid.uuid4().hex

    pdf_filename = f"{unique_id}_{original_name}"

    pdf_path = os.path.join(
        current_app.config["UPLOAD_FOLDER"],
        pdf_filename
    )

    pdf_root, _ = os.path.splitext(pdf_filename)

    excel_filename = pdf_root + ".xlsx"

    excel_path = os.path.join(
        current_app.config["UPLOAD_FOLDER"],
        excel_filename
    )

    print("PDF PATH  :", pdf_path)
    print("EXCEL PATH:", excel_path)

    pdf_file.save(pdf_path)

    # --------------------------------------------------------
    # CONVERT
    # --------------------------------------------------------

    try:

        convert_bank_pdf_to_excel(
            pdf_path,
            excel_path
        )

    except Exception as e:

        current_app.logger.exception(
            "PDF conversion failed"
        )

        flash(
            f"PDF conversion failed: {e}",
            "danger"
        )

        return redirect(
            url_for("admin.bank_pdf_form")
        )

    # --------------------------------------------------------
    # VERIFY
    # --------------------------------------------------------

    if not os.path.exists(excel_path):

        flash(
            "Excel file was not generated.",
            "danger"
        )

        return redirect(
            url_for("admin.bank_pdf_form")
        )

    flash(
        "PDF converted successfully",
        "success"
    )

    return send_file(
        excel_path,
        as_attachment=True,
        download_name=excel_filename
    )


# ============================================================
# NORMALIZE TEXT
# ============================================================

def clean_text(value):
    if not value:
        return ""

    value = str(value)

    value = value.replace("\n", " ")
    value = re.sub(r"\s+", " ", value)

    return value.strip()


# ============================================================
# MEMBER LOOKUP
# ============================================================

#def find_member_by_name(session, name):

   # if not name:
      ###  return None, 0

    #name = clean_text(name).upper()

    #members = session.execute( db.text("""SELECT member_no, name FROM members WHERE name IS NOT NULL """
        #)
    #).fetchall()

    #if not members:
      #  return None, 0

    # --------------------------------------------------------
    # EXACT MATCH
    # --------------------------------------------------------

    #for member in members:

        #member_name = clean_text(
            #member.name   ).upper()

        #if member_name == name:

          #  return ( member.member_no,  100           )

    # --------------------------------------------------------
    # FUZZY MATCH
    # --------------------------------------------------------
"""

    choices = {}

    for member in members:

        member_name = clean_text(
            member.name
        ).upper()

        if member_name:

            choices[member_name] = (
                member.member_no
            )

    if not choices:
        return None, 0

    result = process.extractOne(
        name,
        choices.keys(),
        scorer=fuzz.token_sort_ratio
    )

    if not result:
        return None, 0

    match, score, _ = result

    if score >= 80:

        return (
            choices[match],
            score
        )

    return None, score

"""

# ============================================================
# EXTRACT MEMBER NUMBER
# ============================================================
def normalize_member_no(tx_details):

    if not tx_details:
        return ""

    # --------------------------------------------------------
    # Convert to uppercase for consistent matching.
    # --------------------------------------------------------

    text = str(tx_details).upper()

    # --------------------------------------------------------
    # OCR correction:
    #
    # MO291 -> M0291
    #
    # IMPORTANT:
    # This is used ONLY for member-number detection.
    # It does NOT modify the narration.
    # --------------------------------------------------------

    text = text.replace(
        "O",
        "0"
    )

    # --------------------------------------------------------
    # Normalize whitespace.
    # --------------------------------------------------------

    text = re.sub(
        r"\s+",
        " ",
        text
    ).strip()

    # ========================================================
    # PRIMARY MEMBER REFERENCE
    #
    # Valid examples:
    #
    #   #0020
    #   #0016
    #   #0119
    #   #0007
    #   #0209
    #   #0303
    #   #293
    #   #294
    #   #M0306
    #   #m0307
    #   #M0308
    #   #M0309
    #   #MO291   -> becomes #M0291 after O->0
    #
    # The (?!\d) is important.
    #
    # It prevents something like:
    #
    #   #254769394778
    #
    # from being incorrectly interpreted as M2547.
    # ========================================================

    match = re.search(
        r"#\s*M?\s*(\d{1,4})(?!\d)",
        text
    )

    if match:

        number = match.group(1)

        return (
            f"M{int(number):04d}"
        )

    # ========================================================
    # FALLBACK
    #
    # Some bank records may contain an explicit M reference
    # without the #.
    #
    # Examples:
    #
    #   M0308
    #   M0309
    #
    # Do NOT use a general 1-4 digit search.
    # ========================================================

    match = re.search(
        r"\bM\s*(\d{1,4})(?!\d)",
        text
    )

    if match:

        number = match.group(1)

        return (
            f"M{int(number):04d}"
        )

    # ========================================================
    # NO RELIABLE MEMBER NUMBER
    # ========================================================

    return ""    
def extract_name(tx_details):

    if not tx_details:
        return ""

    # --------------------------------------------------------
    # Example:
    #
    # 00222~ALVIN MAINA
    # --------------------------------------------------------

    if "~" in tx_details:

        parts = tx_details.split("~")

        if len(parts) >= 2:

            name = parts[-1]

            # Remove trailing transaction information
            name = re.split(
                r"\b(?:MPESA|PESALINK|PAYMENT|TRANSFER)\b",
                name,
                flags=re.IGNORECASE
            )[0]

            return clean_text(
                name
            ).upper()

    return ""


# ============================================================
# DATE DETECTION
# ============================================================

DATE_PATTERN = re.compile(
    r"\b\d{2}/\d{2}/\d{4}\b"
)


def extract_date(text):

    if not text:
        return None

    match = DATE_PATTERN.search(
        text
    )

    if not match:
        return None

    try:

        return datetime.strptime(
            match.group(0),
            "%d/%m/%Y"
        )

    except ValueError:

        return None


# ============================================================
# MONEY
# ============================================================

MONEY_PATTERN = re.compile(
    r"^-?[\d,]+\.\d{2}$"
)


def extract_money_values(texts):

    values = []

    for text in texts:

        text = text.strip()

        if not MONEY_PATTERN.fullmatch(
            text
        ):
            continue

        try:

            values.append(
                float(
                    text.replace(",", "")
                )
            )

        except ValueError:
            pass

    return values


# ============================================================
# CREDIT DETECTION
# ============================================================

def contains_credit(text):

    if not text:
        return False

    t = text.upper()

    credit_patterns = [

        r"\bCR\b",

        r"\bCREDIT\b",

        r"\bCR\."

    ]

    return any(
        re.search(pattern, t)
        for pattern in credit_patterns
    )


# ============================================================
# DEBIT DETECTION
# ============================================================

def contains_debit(text):

    if not text:
        return False

    t = text.upper()

    debit_patterns = [

        r"\bDR\b",

        r"\bDEBIT\b",

        r"\bDR\."

    ]

    return any(
        re.search(pattern, t)
        for pattern in debit_patterns
    )


# ============================================================
# MEMBER NUMBER IN BLOCK
# ============================================================

def find_member_no_in_block(block_text):

    member_no = normalize_member_no(
        block_text
    )

    if member_no:

        return member_no

    return ""


# ============================================================
# EXTRACT NARRATION
# ============================================================

def extract_transaction_narration(block):

    if not block:
        return ""

    lines = []

    for line in block:
        line = clean_text(line)

        if line:
            lines.append(line)

    if not lines:
        return ""

    # =========================================================
    # FIRST LINE
    # =========================================================

    first_line = lines[0]

    # Remove transaction date at beginning
    first_line = re.sub(
        r"^\s*\d{2}/\d{2}/\d{4}\s+",
        "",
        first_line,
        count=1
    )

    # Find the next transaction date.
    # Everything before it belongs to the first row.
    trailing_date = re.search(
        r"\s+\d{2}/\d{2}/\d{4}\b",
        first_line
    )

    if trailing_date:

        first_details = first_line[
            :trailing_date.start()
        ].strip()

    else:

        first_details = first_line

    # =========================================================
    # IMPORTANT:
    #
    # If the first line ends with "#m", "#" or "~",
    # it means the Transaction Details continue on the
    # next PDF line.
    #
    # Do NOT append the phone number from the first line.
    # =========================================================

    first_details = re.sub(
        r"\s+\d{8,20}\b\s*$",
        "",
        first_details
    )

    first_details = clean_text(
        first_details
    )

    details_parts = []

    if first_details:
        details_parts.append(
            first_details
        )

    # =========================================================
    # CONTINUATION LINES
    # =========================================================

    for line in lines[1:]:

        line = clean_text(line)

        if not line:
            continue

        # -----------------------------------------------------
        # If this line begins with the continuation of "#m"
        # or "#" from the previous line, it belongs to the
        # Transaction Details.
        # -----------------------------------------------------

        if details_parts:

            previous = details_parts[-1]

            if re.search(
                r"#\s*[M0-9]*$",
                previous,
                flags=re.IGNORECASE
            ):

                # Remove phone number and financial columns
                continuation = re.split(
                    r"\s+\d{8,20}\b",
                    line,
                    maxsplit=1
                )[0].strip()

                if continuation:
                    details_parts[-1] = (
                        previous
                        + continuation
                    )

                continue

        # -----------------------------------------------------
        # Ignore pure financial/date rows
        # -----------------------------------------------------

        if re.fullmatch(
            r"[\d,]+\.\d{2}"
            r"(?:\s+(?:CR|DR))?",
            line,
            flags=re.IGNORECASE
        ):
            continue

        # -----------------------------------------------------
        # Otherwise this is a normal continuation line.
        # -----------------------------------------------------

        details_parts.append(
            line
        )

    # =========================================================
    # RECONSTRUCT TRANSACTION DETAILS
    # =========================================================

    transaction_details = clean_text(
        " ".join(details_parts)
    )

    # Remove spaces around "~"
    transaction_details = re.sub(
        r"\s*~\s*",
        "~",
        transaction_details
    )

    transaction_details = clean_text(
        transaction_details
    )

    # =========================================================
    # FIRST 30 CHARACTERS ONLY
    # =========================================================

    return transaction_details[:35]
    # ============================================================
# FIND CREDIT AMOUNT
# ============================================================

def find_credit_amount(
    block_lines
):

    all_text = []

    for line in block_lines:

        all_text.extend(
            clean_text(line).split()
        )

    numeric_values = (
        extract_money_values(
            all_text
        )
    )

    if not numeric_values:
        return 0.0

    # --------------------------------------------------------
    # Most bank statements have:
    #
    # Debit | Credit | Balance
    #
    # For credit-only transactions:
    #
    # 0.00 | CREDIT | BALANCE
    #
    # --------------------------------------------------------

    if len(numeric_values) >= 3:

        debit = numeric_values[0]
        credit = numeric_values[1]

        if debit == 0 and credit > 0:

            return credit

    # --------------------------------------------------------
    # Two values:
    #
    # Credit | Balance
    # --------------------------------------------------------

    if len(numeric_values) == 2:

        first = numeric_values[0]
        second = numeric_values[1]

        if first > 0:

            return first

        if second > 0:

            return second

    # --------------------------------------------------------
    # Fallback
    # --------------------------------------------------------

    positive = [
        x for x in numeric_values
        if x > 0
    ]

    if positive:

        return positive[0]

    return 0.0


# ============================================================
# BUILD TRANSACTION BLOCKS
# ============================================================
def build_transaction_blocks(page):

    words = page.extract_words(
        use_text_flow=False,
        keep_blank_chars=False
    )

    if not words:
        return []

    # --------------------------------------------------------
    # Group words by approximate Y position
    # --------------------------------------------------------

    rows_by_y = defaultdict(list)

    for word in words:

        y = round(
            float(word["top"]),
            2
        )

        rows_by_y[y].append(word)

    # --------------------------------------------------------
    # Build ordered PDF rows
    # --------------------------------------------------------

    sorted_rows = []

    for y in sorted(rows_by_y.keys()):

        row_words = sorted(
            rows_by_y[y],
            key=lambda w: w["x0"]
        )

        row_text = clean_text(
            " ".join(
                w["text"]
                for w in row_words
            )
        )

        if row_text:
            sorted_rows.append(
                (
                    y,
                    row_text
                )
            )

    # --------------------------------------------------------
    # IMPORTANT
    #
    # A transaction starts when the DATE is at the beginning
    # of the row.
    # --------------------------------------------------------

    date_at_start = re.compile(
        r"^\s*\d{2}/\d{2}/\d{4}\b"
    )

    blocks = []

    current_block = []

    for y, text in sorted_rows:

        upper_text = text.upper()

        if (
            "REFERENCE NO" in upper_text
            and "TRANSACTION DETAILS" in upper_text
        ):
            continue

        if (
            "TRANS DATE" in upper_text
            and "BOOK BALANCE" in upper_text
        ):
            continue

        if date_at_start.match(text):

            if current_block:
                blocks.append(
                    current_block
                )

            current_block = [
                text
            ]

        else:

            if current_block:

                current_block.append(
                    text
                )

    if current_block:
        blocks.append(
            current_block
        )

    return blocks
    
    
def build_transaction_detail_blocks(page):

    words = page.extract_words(
        use_text_flow=False,
        keep_blank_chars=False
    )

    if not words:
        return []

    # --------------------------------------------------------
    # PDF column boundaries
    #
    # Transaction Details starts around X=119
    # Transaction Reference starts around X=406
    #
    # Therefore we only accept words whose X0 falls inside
    # the Transaction Details column.
    # --------------------------------------------------------

    DETAILS_X_START = 110.0
    DETAILS_X_END = 405.0

    # --------------------------------------------------------
    # Group words by approximate Y position
    # --------------------------------------------------------

    rows_by_y = defaultdict(list)

    for word in words:

        y = round(
            float(word["top"]),
            2
        )

        rows_by_y[y].append(word)

    # --------------------------------------------------------
    # Build ordered PDF rows
    # --------------------------------------------------------

    sorted_rows = []

    for y in sorted(rows_by_y.keys()):

        row_words = sorted(
            rows_by_y[y],
            key=lambda w: w["x0"]
        )

        # Full row text is used ONLY to detect
        # the beginning of a new transaction.
        row_text = clean_text(
            " ".join(
                w["text"]
                for w in row_words
            )
        )

        if not row_text:
            continue

        # ----------------------------------------------------
        # Extract ONLY Transaction Details column words
        # ----------------------------------------------------

        detail_words = [
            w
            for w in row_words
            if (
                DETAILS_X_START
                <= float(w["x0"])
                < DETAILS_X_END
            )
        ]

        detail_text = clean_text(
            " ".join(
                w["text"]
                for w in detail_words
            )
        )

        sorted_rows.append(
            (
                y,
                row_text,
                detail_text
            )
        )

    # --------------------------------------------------------
    # Transaction starts when DATE is at beginning of row
    # --------------------------------------------------------

    date_at_start = re.compile(
        r"^\s*\d{2}/\d{2}/\d{4}\b"
    )

    detail_blocks = []

    current_detail_lines = []

    for y, row_text, detail_text in sorted_rows:

        upper_text = row_text.upper()

        # ----------------------------------------------------
        # Ignore headers
        # ----------------------------------------------------

        if (
            "REFERENCE NO" in upper_text
            and "TRANSACTION DETAILS" in upper_text
        ):
            continue

        if (
            "TRANS DATE" in upper_text
            and "BOOK BALANCE" in upper_text
        ):
            continue

        # ----------------------------------------------------
        # New transaction
        # ----------------------------------------------------

        if date_at_start.match(row_text):

            if current_detail_lines:

                detail_blocks.append(
                    join_transaction_detail_lines(
                        current_detail_lines
                    )
                )

            current_detail_lines = []

            if detail_text:
                current_detail_lines.append(
                    detail_text
                )

        else:

            # ------------------------------------------------
            # Continuation line.
            #
            # Only keep it if it belongs to the
            # Transaction Details column.
            # ------------------------------------------------

            if current_detail_lines and detail_text:

                current_detail_lines.append(
                    detail_text
                )

    # --------------------------------------------------------
    # Last transaction
    # --------------------------------------------------------

    if current_detail_lines:

        detail_blocks.append(
            join_transaction_detail_lines(
                current_detail_lines
            )
        )

    return detail_blocks
    
def join_transaction_detail_lines(lines):

    if not lines:
        return ""

    result = ""

    for line in lines:

        line = clean_text(line)

        if not line:
            continue

        if not result:
            result = line
            continue

        # ----------------------------------------------------
        # Join PDF-wrapped transaction references without
        # inserting an unwanted space.
        #
        # Examples:
        #
        #   ...#m + 0307
        #   ...# + m0307
        #   ...~ + 254...
        #   ..._ + 400222
        #   ...412673 + #m0308
        # ----------------------------------------------------

        if (
            re.search(
                r"(?:#m|#|~|_)$",
                result,
                flags=re.IGNORECASE
            )
            or re.match(
                r"^[#~_]",
                line
            )
        ):
            result += line

        else:
            result += " " + line

    return clean_text(result)
# ============================================================
# MAIN CONVERTER
# ===========
def convert_bank_pdf_to_excel(
    pdf_path,
    excel_path
):

    rows = []

    skipped_blocks = []

    # --------------------------------------------------------
    # OPEN PDF
    # --------------------------------------------------------

    with pdfplumber.open(
        pdf_path
    ) as pdf:

        for page_number, page in enumerate(
            pdf.pages,
            start=1
        ):

            # ------------------------------------------------
            # BUILD TRANSACTION BLOCKS
            #
            # Full blocks are used for:
            # - date
            # - credit/debit detection
            # - credit amount
            #
            # ------------------------------------------------

            blocks = build_transaction_blocks(
                page
            )

            # ------------------------------------------------
            # BUILD TRANSACTION DETAILS ONLY
            #
            # This extracts ONLY the PDF's
            # Transaction Details column.
            #
            # Transaction Reference 078CB...
            # is excluded by X position.
            #
            # ------------------------------------------------

            detail_blocks = build_transaction_detail_blocks(
                page
            )

            # ------------------------------------------------
            # DEBUG PDF WORD POSITIONS
            #
            # Keep this temporarily so we can verify the
            # actual PDF column positions.
            # ------------------------------------------------

            for word in page.extract_words(
                use_text_flow=False,
                keep_blank_chars=False
            ):

                current_app.logger.warning(
                    "PDF WORD PAGE=%s TEXT=%r X0=%s X1=%s TOP=%s",
                    page_number,
                    word["text"],
                    word["x0"],
                    word["x1"],
                    word["top"]
                )

            # ------------------------------------------------
            # DEBUG BLOCK COUNT
            # ------------------------------------------------

            current_app.logger.warning(
                "BLOCK COUNT PAGE=%s FULL=%s DETAILS=%s",
                page_number,
                len(blocks),
                len(detail_blocks)
            )

            # ------------------------------------------------
            # PROCESS TRANSACTION BLOCKS
            # ------------------------------------------------

            for block_number, block in enumerate(
                blocks,
                start=1
            ):

                # ------------------------------------------------
                # GET MATCHING TRANSACTION DETAILS BLOCK
                # ------------------------------------------------

                detail_index = block_number - 1

                if detail_index < len(
                    detail_blocks
                ):

                    transaction_details = (
                        detail_blocks[
                            detail_index
                        ]
                    )

                else:

                    transaction_details = ""

                # ------------------------------------------------
                # DEBUG TRANSACTION DETAILS
                # ------------------------------------------------

                current_app.logger.warning(
                    "DETAIL DEBUG PAGE=%s BLOCK=%s: %s",
                    page_number,
                    block_number,
                    transaction_details
                )

                current_app.logger.warning(
                    "BLOCK DEBUG PAGE=%s BLOCK=%s:\n%s",
                    page_number,
                    block_number,
                    "\n".join(block)
                )

                # ------------------------------------------------
                # FULL BLOCK TEXT
                #
                # Used only for transaction-level information.
                # Do NOT use this for member number/narration.
                # ------------------------------------------------

                block_text = clean_text(
                    " ".join(block)
                )

                if not block_text:
                    continue

                # =================================================
                # IGNORE BALANCE / NON-TRANSACTION BLOCKS
                # =================================================

                block_upper = block_text.upper()

                balance_phrases = [
                    "BROUGHT FORWARD BALANCE",
                    "BALANCE BROUGHT FORWARD",
                    "CARRIED FORWARD BALANCE",
                    "BALANCE CARRIED FORWARD",
                    "BROUGHT FORWARD",
                    "CARRIED FORWARD",
                    "OPENING BALANCE",
                    "CLOSING BALANCE"
                ]

                if any(
                    phrase in block_upper
                    for phrase in balance_phrases
                ):

                    current_app.logger.info(
                        "Ignoring balance block - "
                        "PAGE %s BLOCK %s: %s",
                        page_number,
                        block_number,
                        block_text
                    )

                    continue

                # =================================================
                # DATE
                # =================================================

                tx_date = extract_date(
                    block_text
                )

                if not tx_date:
                    continue

                # =================================================
                # CREDIT / DEBIT
                # =================================================

                has_credit = contains_credit(
                    block_text
                )

                has_debit = contains_debit(
                    block_text
                )

                # ------------------------------------------------
                # If explicitly DR and no CR,
                # reject transaction.
                # ------------------------------------------------

                if (
                    has_debit
                    and not has_credit
                ):

                    continue

                # =================================================
                # CREDIT AMOUNT
                # =================================================

                credit_amount = find_credit_amount(
                    block
                )

                if credit_amount <= 0:

                    skipped_blocks.append({
                        "page": page_number,
                        "block": block_number,
                        "reason": "No credit amount",
                        "text": block_text
                    })

                    continue

                # =================================================
                # NARRATION
                #
                # EXACTLY FIRST 30 CHARACTERS OF THE
                # TRANSACTION DETAILS COLUMN.
                #
                # NEVER use:
                # - database member name
                # - fuzzy matching
                # - extracted name
                # - transaction reference
                # =================================================

                narration = transaction_details[
                    :35
                ]

                # =================================================
                # MEMBER NUMBER
                #
                # ONLY search the Transaction Details column.
                #
                # The 078CB... Transaction Reference column
                # is NOT included.
                # =================================================

                member_no = find_member_no_in_block(
                    transaction_details
                )

                # =================================================
                # PROTECTION AGAINST DATE BECOMING MEMBER NUMBER
                # =================================================

                if member_no:

                    date_years = re.findall(
                        r"\b\d{4}\b",
                        block_text
                    )

                    for year in date_years:

                        if (
                            member_no
                            == f"M{year}"
                        ):

                            member_no = ""

                            break

                # =================================================
                # KEEP VALID TRANSACTION EVEN IF MEMBER UNKNOWN
                # =================================================

                rows.append({

                    "bank_txn_date": tx_date,

                    "credit_amount": (
                        round(
                            credit_amount,
                            2
                        )
                    ),

                    "member_no": member_no,

                    "narration": narration,

                    "transaction_details": (
                        transaction_details
                    ),

                    "source_page": page_number

                })

    # ========================================================
    # VALIDATION
    # ========================================================

    if not rows:

        raise ValueError(
            "No valid credit transactions found"
        )

    # ========================================================
    # DATAFRAME
    # ========================================================

    df = pd.DataFrame(
        rows
    )

    df["credit_amount"] = (
        df["credit_amount"]
        .astype(float)
        .round(2)
    )

    # --------------------------------------------------------
    # SORT CHRONOLOGICALLY
    # --------------------------------------------------------

    df = df.sort_values(
        by=[
            "bank_txn_date",
            "source_page"
        ]
    )

    # ========================================================
    # EXCEL EXPORT
    # ========================================================

    df.to_excel(
        excel_path,
        index=False
    )

    # ========================================================
    # LOGGING
    # ========================================================

    current_app.logger.info(
        "PDF conversion complete. "
        "Transactions extracted: %s",
        len(df)
    )

    current_app.logger.info(
        "Transactions without member number: %s",
        len(
            df[
                df["member_no"]
                .fillna("")
                .eq("")
            ]
        )
    )

    # ========================================================
    # SKIPPED TRANSACTIONS
    # ========================================================

    if skipped_blocks:

        current_app.logger.warning(
            "Skipped transaction blocks: %s",
            len(skipped_blocks)
        )

        for item in skipped_blocks[:20]:

            current_app.logger.warning(
                "PAGE %s BLOCK %s: %s",
                item["page"],
                item["block"],
                item["reason"]
            )
###LIST LOANS PENDING
@admin_bp.route('/loans')
@login_required
def loans_view():
    sql = """
    SELECT
        l.member_no,
        l.loan_amount AS principal_amount,
        (ls.principal_due + ls.interest_due) AS monthly_total_repayment,
        l.balance,
        l.disbursed_date,
        l.loan_period,
        l.status
    FROM loans l
    LEFT JOIN loan_schedules ls
        ON ls.loan_no = l.loan_no
       AND ls.status = 'DUE'
       AND ls.installment_no = (
            SELECT MIN(installment_no)
            FROM loan_schedules
            WHERE loan_no = l.loan_no
              AND status = 'DUE'
       )
    ORDER BY l.disbursed_date DESC
    """
    result = db.session.execute(text(sql)).fetchall()
    return render_template('admin/loans.html', loans=result)

#### LOAN ARREARS
@admin_bp.route('/loans/arrears')
@login_required
def loan_arrears_view():
    sql = """
    SELECT
        a.member_number,
        a.loan_number,
        a.monthly_repayment,
        a.total_due_amount,
        a.no_of_months_not_paid,
        t.last_date_paid,
        a.loan_balance,
        a.principle_amount
    FROM (
        SELECT
            l.loan_no AS loan_number,
            l.member_no AS member_number,

            -- 🔹 Monthly repayment = oldest unpaid installment
            MIN(
                COALESCE(ls.principal_due,0) + COALESCE(ls.interest_due,0)
            ) AS monthly_repayment,

            -- 🔹 Total arrears (all overdue installments)
            SUM(
                (COALESCE(ls.principal_due,0) + COALESCE(ls.interest_due,0))
              - (COALESCE(ls.principal_paid,0) + COALESCE(ls.interest_paid,0))
            ) AS total_due_amount,

            COUNT(*) AS no_of_months_not_paid,

            l.balance AS loan_balance,
            l.loan_amount AS principle_amount

        FROM loans l
        JOIN loan_schedules ls
            ON ls.loan_no = l.loan_no

        WHERE
            l.status IN ('Active')
            AND ls.due_date < CURRENT_DATE
            AND (
                COALESCE(ls.principal_paid,0)
              + COALESCE(ls.interest_paid,0)
            ) < (
                COALESCE(ls.principal_due,0)
              + COALESCE(ls.interest_due,0)
            )

        GROUP BY
            l.loan_no,
            l.member_no,
            l.balance,
            l.loan_amount
    ) a

    LEFT JOIN (
        SELECT
            member_no,
            MAX(bank_txn_date) AS last_date_paid
        FROM transactions
        WHERE tran_type IN ('ASSET')
        GROUP BY member_no
    ) t ON t.member_no = a.member_number

    ORDER BY
        a.no_of_months_not_paid DESC,
        a.total_due_amount DESC;
    """
    arrears = db.session.execute(text(sql)).fetchall()
    return render_template('admin/loan_arrears.html', arrears=arrears)

###AUTO LOAD LOAN SCEDULES
from datetime import date

@admin_bp.route('/loans/<loan_no>/schedules')
@login_required
def view_loan_schedules_auto(loan_no):
    loan = Loan.query.filter_by(loan_no=loan_no).first_or_404()

    schedules = LoanSchedule.query.filter_by(
        loan_no=loan_no
    ).order_by(LoanSchedule.installment_no).all()

    return render_template(
        'admin/member_loan_schedules.html',
        loan=loan,
        schedules=schedules,
        today=date.today()   

    )

###export loan schedules to PDF
@admin_bp.route('/loans/<loan_no>/schedules/excel')
@login_required
def export_loan_schedules_excel(loan_no):
    import pandas as pd
    from flask import send_file
    from io import BytesIO

    schedules = LoanSchedule.query.filter_by(
        loan_no=loan_no
    ).order_by(LoanSchedule.installment_no).all()

    data = [{
        'Installment': s.installment_no,
        'Due Date': s.due_date,
        'Principal Due': s.principal_due,
        'Interest Due': s.interest_due,
        'Principal Paid': s.principal_paid or 0,
        'Interest Paid': s.interest_paid or 0,
        'Status': s.status
    } for s in schedules]

    df = pd.DataFrame(data)

    output = BytesIO()
    df.to_excel(output, index=False, sheet_name='Loan Schedules')
    output.seek(0)

    return send_file(
        output,
        as_attachment=True,
        download_name=f'loan_schedules_{loan_no}.xlsx',
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
@admin_bp.route('/loans/<loan_no>/schedules/pdf')
@login_required
def export_loan_schedules_pdf(loan_no):
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib import colors
    from io import BytesIO

    loan = Loan.query.filter_by(loan_no=loan_no).first_or_404()
    schedules = LoanSchedule.query.filter_by(
        loan_no=loan_no
    ).order_by(LoanSchedule.installment_no).all()

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4)

    styles = getSampleStyleSheet()
    elements = []

    elements.append(Paragraph(
        f"<b>Loan Schedules</b><br/>Member: {loan.member_no} | Loan No: {loan.loan_no}",
        styles['Normal']
    ))

    table_data = [[
        'Inst', 'Due Date', 'Principal Due', 'Interest Due',
        'Principal Paid', 'Interest Paid', 'Status'
    ]]

    for s in schedules:
        table_data.append([
            s.installment_no,
            s.due_date.strftime('%Y-%m-%d'),
            f"{s.principal_due:,.2f}",
            f"{s.interest_due:,.2f}",
            f"{(s.principal_paid or 0):,.2f}",
            f"{(s.interest_paid or 0):,.2f}",
            s.status
        ])

    table = Table(table_data, repeatRows=1)
    table.setStyle(TableStyle([
        ('GRID', (0,0), (-1,-1), 0.5, colors.grey),
        ('BACKGROUND', (0,0), (-1,0), colors.lightgrey),
        ('ALIGN', (2,1), (-2,-1), 'RIGHT'),
    ]))

    elements.append(table)
    doc.build(elements)

    buffer.seek(0)
    return send_file(
        buffer,
        as_attachment=True,
        download_name=f'loan_schedules_{loan_no}.pdf',
        mimetype='application/pdf'
    )


###RECALCULATE INTEREST ON LOANS DUE
@admin_bp.route('/loans/<loan_no>/recalculate-interest')
@login_required
def recalculate_loan_interest(loan_no):

    loan = Loan.query.filter_by(loan_no=loan_no).first_or_404()

    schedules = LoanSchedule.query.filter(
        LoanSchedule.loan_no == loan_no
    ).order_by(LoanSchedule.installment_no).all()

    if not schedules:
        flash('No schedules found.', 'info')
        return redirect(request.referrer)

    today = date.today()
    monthly_rate = Decimal(loan.interest_rate) / Decimal(100) / Decimal(12)

    # Start with actual outstanding balance
    outstanding_balance = loan.balance

    for s in schedules:

        # If schedule already fully paid → skip
        if s.principal_paid >= s.principal_due:
            continue

        # Past due month
        if s.due_date < today:

            # Interest on full outstanding (no reduction)
            interest = outstanding_balance * monthly_rate
            s.interest_due = round(interest, 2)

            # DO NOT reduce outstanding balance
            # because principal not paid

        else:
            # Future schedule → assume reducing balance
            interest = outstanding_balance * monthly_rate
            s.interest_due = round(interest, 2)

            # Reduce only by scheduled principal
            outstanding_balance -= s.principal_due

    db.session.commit()

    flash('Loan interest recalculated successfully.', 'success')
    return redirect(request.referrer)
##ARREARS AS PDF 

@admin_bp.route('/loans/arrears/pdf')
@login_required
def export_loan_arrears_pdf():
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib import colors
    from io import BytesIO
    from datetime import date

    sql = """
    SELECT
        a.member_number,
        a.loan_no,
        a.monthly_repayment,
        a.no_of_months_not_paid,
        a.total_due_amount,
        a.loan_balance,
        a.principle_amount,
        t.last_date_paid
    FROM (
        SELECT
            l.loan_no,
            l.member_no AS member_number,

            MIN(
                COALESCE(ls.principal_due,0) + COALESCE(ls.interest_due,0)
            ) AS monthly_repayment,

            SUM(
                (COALESCE(ls.principal_due,0) + COALESCE(ls.interest_due,0))
              - (COALESCE(ls.principal_paid,0) + COALESCE(ls.interest_paid,0))
            ) AS total_due_amount,

            COUNT(*) AS no_of_months_not_paid,

            l.balance AS loan_balance,
            l.loan_amount AS principle_amount

        FROM loans l
        JOIN loan_schedules ls
            ON ls.loan_no = l.loan_no
        WHERE
            l.status IN ('Active')
            AND ls.due_date < CURRENT_DATE
            AND (
                COALESCE(ls.principal_paid,0)
              + COALESCE(ls.interest_paid,0)
            ) < (
                COALESCE(ls.principal_due,0)
              + COALESCE(ls.interest_due,0)
            )
        GROUP BY
            l.loan_no,
            l.member_no,
            l.balance,
            l.loan_amount
    ) a
    LEFT JOIN (
        SELECT
            member_no,
            MAX(bank_txn_date) AS last_date_paid
        FROM transactions
        WHERE tran_type IN ('ASSET')
        GROUP BY member_no
    ) t ON t.member_no = a.member_number
    ORDER BY
        a.no_of_months_not_paid DESC,
        a.total_due_amount DESC;
    """

    rows = db.session.execute(text(sql)).fetchall()

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4)

    styles = getSampleStyleSheet()
    elements = []

    elements.append(Paragraph(
        "<b>Loan Arrears Summary Report</b>", styles['Title']
    ))
    elements.append(Paragraph(
        f"Report Date: {date.today().strftime('%Y-%m-%d')}", styles['Normal']
    ))
    elements.append(Spacer(1, 12))

    table_data = [[
        'Member No', 'Loan No', 'Monthly Repayment',
        'Months in Arrears', 'Total Arrears',
        'Loan Balance', 'Principal', 'Last Paid'
    ]]

    total_arrears = 0

    for r in rows:
        total_arrears += r.total_due_amount or 0
        table_data.append([
            r.member_number,
            r.loan_no,
            f"{r.monthly_repayment:,.2f}",
            r.no_of_months_not_paid,
            f"{r.total_due_amount:,.2f}",
            f"{r.loan_balance:,.2f}",
            f"{r.principle_amount:,.2f}",
            r.last_date_paid.strftime('%Y-%m-%d') if r.last_date_paid else 'Never'
        ])

    table_data.append([
        '', '', '', 'TOTAL',
        f"{total_arrears:,.2f}", '', '', ''
    ])

    table = Table(table_data, repeatRows=1)
    table.setStyle(TableStyle([
        ('GRID', (0,0), (-1,-1), 0.5, colors.grey),
        ('BACKGROUND', (0,0), (-1,0), colors.lightgrey),
        ('BACKGROUND', (0,-1), (-1,-1), colors.whitesmoke),
        ('ALIGN', (2,1), (-2,-2), 'RIGHT'),
        ('TEXTCOLOR', (4,1), (4,-2), colors.red),
        ('FONT', (0,0), (-1,0), 'Helvetica-Bold'),
        ('FONT', (0,-1), (-1,-1), 'Helvetica-Bold'),
    ]))

    elements.append(table)
    doc.build(elements)

    buffer.seek(0)
    return send_file(
        buffer,
        as_attachment=True,
        download_name='loan_arrears_summary.pdf',
        mimetype='application/pdf'
    )


###Calculate %PAR
@admin_bp.route('/loans/par')
@login_required
def loan_par_view():
    sql = """
    WITH arrears_loans AS (
        SELECT DISTINCT l.loan_no, l.balance
        FROM loans l
        JOIN loan_schedules ls
            ON ls.loan_no = l.loan_no
        WHERE
            l.status IN ('Active')
            AND ls.due_date < CURRENT_DATE
            AND (
                COALESCE(ls.principal_paid,0)
              + COALESCE(ls.interest_paid,0)
            ) < (
                COALESCE(ls.principal_due,0)
              + COALESCE(ls.interest_due,0)
            )
    )
    SELECT
        (SELECT SUM(balance)
         FROM loans
         WHERE status IN ('Active')
        ) AS total_portfolio,

        (SELECT SUM(balance)
         FROM arrears_loans
        ) AS portfolio_at_risk;
    """

    result = db.session.execute(text(sql)).fetchone()

    total = result.total_portfolio or 0
    risk = result.portfolio_at_risk or 0
    par = round((risk / total * 100), 2) if total else 0

    return render_template(
        'admin/loan_par.html',
        total_portfolio=total,
        portfolio_at_risk=risk,
        par_percentage=par
    )
@admin_bp.route('/members/beneficiaries', methods=['POST'])
@login_required
def save_beneficiaries():
    member_no = request.form.get('member_no')
    if not member_no:
        flash('Member not specified', 'danger')
        return redirect(request.referrer)

    names = request.form.getlist('ben_full_name[]')
    relations = request.form.getlist('ben_relationship[]')
    contacts = request.form.getlist('ben_contact[]')
    percentages = request.form.getlist('ben_percentage[]')

    # ---------- BASIC VALIDATION ----------
    if not names:
        flash('Please add at least one beneficiary', 'danger')
        return redirect(request.referrer)

    if not (len(names) == len(relations) == len(contacts) == len(percentages)):
        flash('Beneficiary rows are inconsistent. Please review.', 'danger')
        return redirect(request.referrer)

    # ---------- FIELD-LEVEL VALIDATION ----------
    total_percentage = 0
    beneficiaries_data = []

    for i in range(len(names)):
        name = names[i].strip()
        relationship = relations[i].strip()
        contact = contacts[i].strip()
        percentage = percentages[i]

        if not name or not relationship or not contact or not percentage:
            flash('All beneficiary fields are required', 'danger')
            return redirect(request.referrer)

        try:
            percentage = float(percentage)
        except ValueError:
            flash('Invalid percentage value', 'danger')
            return redirect(request.referrer)

        if percentage <= 0:
            flash('Beneficiary percentage must be greater than zero', 'danger')
            return redirect(request.referrer)

        total_percentage += percentage

        beneficiaries_data.append({
            "full_name": name,
            "relationship": relationship,
            "contact": contact,
            "percentage": percentage
        })

    # ---------- BUSINESS RULE ----------
    if round(total_percentage, 2) != 100.00:
        flash('Total beneficiary percentage must be exactly 100%', 'danger')
        return redirect(request.referrer)

    # ---------- SAVE ----------
    Beneficiary.query.filter_by(member_no=member_no).delete()

    for b in beneficiaries_data:
        ben = Beneficiary(
            member_no=member_no,
            full_name=b["full_name"],
            relationship=b["relationship"],
            contact=b["contact"],
            percentage=b["percentage"]
        )
        db.session.add(ben)

    # ---------- AUDIT ----------
    log_activity(
        action="Updated beneficiaries",
        entity_type="BENEFICIARY",
        entity_id=member_no,
        event_type="UPDATE",
        details=f"{len(beneficiaries_data)} beneficiaries saved",
        after_data=beneficiaries_data
    )

    db.session.commit()
    flash('Beneficiaries updated successfully', 'success')
    return redirect(request.referrer)



## ADD NEXT OF KINS

@admin_bp.route('/members/next-of-kin', methods=['POST'])
@login_required
def save_next_of_kin():
    member_no = request.form.get('member_no')
    if not member_no:
        flash('Member not specified', 'danger')
        return redirect(request.referrer)

    member = Member.query.filter_by(member_no=member_no).first()
    if not member:
        flash('Invalid member selected', 'danger')
        return redirect(request.referrer)

    # ✅ MATCH FORM FIELD NAMES
    full_name = request.form.get('full_name')
    if not full_name or not full_name.strip():
        flash('Next of kin full name is required', 'danger')
        return redirect(request.referrer)

    relationship = request.form.get('relationship')
    phone = request.form.get('phone')
    id_number = request.form.get('id_number')

    nok = NextOfKin.query.filter_by(member_no=member_no).first()
    if not nok:
        nok = NextOfKin(member_no=member_no)
        db.session.add(nok)

    nok.full_name = full_name.strip()
    nok.relationship = relationship.strip() if relationship else None
    nok.phone = phone.strip() if phone else None
    nok.id_number = id_number.strip() if id_number else None

    log_activity(
        action="Saved next of kin",
        entity_type="NEXT_OF_KIN",
        entity_id=member_no,
        event_type="UPDATE",
        details=f"NOK: {nok.full_name}"
    )

    db.session.commit()
    flash('Next of kin saved successfully', 'success')
    return redirect(request.referrer)


##member update

@admin_bp.route('/members/update', methods=['POST'])
@login_required
def update_member():
    print("LOG_ACTIVITY FROM:", log_activity.__module__)
    print("LOG_ACTIVITY SIG:", __import__("inspect").signature(log_activity))

    member_no = request.form.get('member_no')
    member = Member.query.filter_by(member_no=member_no).first_or_404()

    before = {
        "name": member.name,
        "phone": member.phone,
        "email": member.email,
        "id_no": member.id_no
    }

    member.name = request.form.get('name')
    member.phone = request.form.get('phone')
    member.email = request.form.get('email')
    member.id_no = request.form.get('id_no')
    member.congregation = request.form.get('congregation')
    member.gender = request.form.get('gender')

    after = {
        "name": member.name,
        "phone": member.phone,
        "email": member.email,
        "id_no": member.id_no
    }

    log_activity(
        action="Updated member profile",
        entity_type="MEMBER",
        entity_id=member.member_no,
        event_type="UPDATE",
        before_data=before,
        after_data=after
    )

    db.session.commit()
    flash("Member updated successfully", "success")
    return redirect(request.referrer)

@admin_bp.route('/members')
@login_required
def members_list():
    members = Member.query.order_by(Member.member_no).all()

    return render_template(
        'admin/members_list.html',
        members=members
    )


@admin_bp.route('/view-member', methods=['GET', 'POST'])
@login_required
def view_member_lookup():
    member = None
    next_of_kin = None
    beneficiaries = []

    if request.method == 'POST':
        member_no = request.form.get('member_no')

        member = Member.query.filter_by(member_no=member_no).first()

        if member:
            next_of_kin = NextOfKin.query.filter_by(member_no=member_no).first()
            beneficiaries = Beneficiary.query.filter_by(member_no=member_no).all()
        else:
            flash('Member not found', 'danger')

    return render_template(
        'admin/view_member_lookup.html',
        member=member,
        next_of_kin=next_of_kin,
        beneficiaries=beneficiaries
    )


@admin_bp.route('/users/<int:user_id>/unlock', methods=['POST'])
@login_required
def unlock_user(user_id):
    # 🔐 Ensure only admins can unlock
    if current_user.role != 'admin':
        flash("Unauthorized action.", "danger")
        return redirect(request.referrer)

    user = User.query.get_or_404(user_id)

    # Reset lockout fields
    user.failed_login_attempts = 0
    user.account_locked_until = None
    db.session.commit()

    # Audit log
    log_activity(
        action="Admin unlocked user account",
        entity_type="USER",
        entity_id=user.id,
        event_type="ACCOUNT_UNLOCKED",
        details=f"User {user.username} unlocked by admin {current_user.username}",
        auto_commit=True
    )

    flash(f"User {user.username} has been unlocked.", "success")
    return redirect(request.referrer)
    
### chart of accounts reports

from datetime import date
from dateutil.relativedelta import relativedelta
from sqlalchemy import func
from flask import render_template
from sacco_app.extensions import db
from sacco_app.models.transactions import Transaction
from sacco_app.models.gl_opening_balance import GLOpeningBalance
from flask_login import login_required


def coa_data(from_date, to_date):
    rows = (
        db.session.query(
            Transaction.gl_account,
            func.coalesce(func.sum(Transaction.debit_amount), 0).label("debit"),
            func.coalesce(func.sum(Transaction.credit_amount), 0).label("credit")
        )
        .filter(Transaction.created_at.between(from_date, to_date))
        .group_by(Transaction.gl_account)
        .all()
    )

    data = []

    for r in rows:
        opening = (
            db.session.query(GLOpeningBalance.opening_balance)
            .filter(
                GLOpeningBalance.gl_account == r.gl_account,
                GLOpeningBalance.year == from_date.year
            )
            .scalar()
        ) or 0

        balance = opening + (r.debit - r.credit)

        data.append({
            "gl_account": r.gl_account,
            "opening": opening,
            "debit": r.debit,
            "credit": r.credit,
            "balance": balance
        })

    return data


from datetime import date,time
@admin_bp.route('/coa-balances')
@login_required
def coa_balances():
        # ✅ ALWAYS define selected_year
    selected_year = int(request.args.get('year', date.today().year))

    jan_1 = date(selected_year, 1, 1)

    # If viewing current year, stop at today; otherwise Dec 31
    if selected_year == date.today().year:
        end_date = date.today()
    else:
        end_date = date(selected_year, 12, 31)

    month_start = date(selected_year, end_date.month, 1)
    today = date.today()

    # -------- DATE RANGES --------
    jan_1 = date(today.year, 1, 1)
    month_start = date(today.year, today.month, 1)

    # -------- MAIN DATA --------
    ytd = coa_data(jan_1, today)
    month = coa_data(month_start, today)
    start_today = datetime.combine(date.today(), time.min)
    end_today = datetime.combine(date.today(), time.max)

    today_data = coa_data(start_today, end_today)


    # -------- MONTH vs LAST MONTH --------
    last_month_start = month_start - relativedelta(months=1)
    last_month_end = month_start - relativedelta(days=1)

    current_month = {
        r["gl_account"]: r["debit"] - r["credit"]
        for r in coa_data(month_start, today)
    }

    last_month = {
        r["gl_account"]: r["debit"] - r["credit"]
        for r in coa_data(last_month_start, last_month_end)
    }

    comparison = []
    for gl, current in current_month.items():
        prev = last_month.get(gl, 0)
        comparison.append({
            "gl_account": gl,
            "change": current - prev
        })

    return render_template(
        "admin/coa_balances.html",
        ytd=ytd,
        month=month,
        today=today_data,
        comparison={c["gl_account"]: c["change"] for c in comparison},
        selected_year=selected_year
    )


##coa REPORT TOEXCELL
from datetime import date,time
from sqlalchemy import func, case
from openpyxl import Workbook
from flask import send_file
import io

@admin_bp.route('/coa/export/<period>')
@login_required
def export_coa(period):
    today = date.today()

    if period == "ytd":
        from_date = date(today.year, 1, 1)
    elif period == "month":
        from_date = date(today.year, today.month, 1)
    elif period == "today":
        from_date = today
    else:
        flash("Invalid export period", "danger")
        return redirect(request.referrer)

    rows = (
        db.session.query(
            Transaction.gl_account,
            func.sum(
                case((Transaction.debit_amount > 0, Transaction.debit_amount), else_=0)
            ).label("debit"),
            func.sum(
                case((Transaction.credit_amount > 0, Transaction.credit_amount), else_=0)
            ).label("credit"),
            (
                func.sum(
                    case((Transaction.debit_amount > 0, Transaction.debit_amount), else_=0)
                ) -
                func.sum(
                    case((Transaction.credit_amount > 0, Transaction.credit_amount), else_=0)
                )
            ).label("balance")
        )
        .filter(Transaction.created_at.between(from_date, today))
        .group_by(Transaction.gl_account)
        .order_by(Transaction.gl_account)
        .all()
    )

    # ---------- Excel ----------
    wb = Workbook()
    ws = wb.active
    ws.title = "COA Balances"

    ws.append(["GL Account", "Debit", "Credit", "Balance"])

    for r in rows:
        ws.append([
            r.gl_account,
            float(r.debit or 0),
            float(r.credit or 0),
            float(r.balance or 0)
        ])

    stream = io.BytesIO()
    wb.save(stream)
    stream.seek(0)

    return send_file(
        stream,
        as_attachment=True,
        download_name=f"coa_balances_{period}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
####COA GL_DRIL DOWN

@admin_bp.route('/coa/<gl_account>/transactions')
@login_required
def coa_transactions(gl_account):
    from datetime import date

    today = date.today()
    year_start = date(today.year, 1, 1)

    txns = (
        Transaction.query
        .filter(
            Transaction.gl_account == gl_account,
            Transaction.created_at >= year_start
        )
        .order_by(Transaction.created_at.desc())
        .all()
    )

    return render_template(
        "admin/coa_transactions.html",
        gl_account=gl_account,
        transactions=txns
    )


from datetime import date
from sacco_app.services.accounting_service import generate_opening_balances
from sacco_app.utils.audit import log_activity

## GENERATE OPENING BALANCE
@admin_bp.route('/coa/generate-opening/<int:year>', methods=['POST'])
@login_required
def generate_opening(year):
    if current_user.role != 'admin':
        flash("Unauthorized action", "danger")
        return redirect(request.referrer)

    created = generate_opening_balances(year)

    log_activity(
        action="Generate opening balances",
        details=f"Generated {created} opening balances for year {year}"
    )

    flash(
        f"Opening balances generated for {year} "
        f"({created} GL accounts created)",
        "success"
    )

    return redirect(url_for('admin.coa_balances', year=year))

## member_lookup

@admin_bp.route('/members/lookup/<member_no>')
@login_required
def lookup_member(member_no):
    member = Member.query.filter_by(member_no=member_no).first()
    if not member:
        return {"found": False}
    return {"found": True, "name": member.name}


#charging membership fee

@admin_bp.route("/fees/membership", methods=["GET", "POST"])
@login_required
def charge_membership_fee():
    if request.method == "GET":
        return render_template("admin/charge_membership_fee.html")

    member_no = request.form["member_no"]
    amount = Decimal(request.form["amount"])
    narration = request.form["narration"]

    member = Member.query.filter_by(member_no=member_no).first()
    savings = SaccoAccount.query.filter_by(member_no=member_no, account_type="SAVINGS").first()
    reg_fee = SaccoAccount.query.filter_by(account_number="M000GL_REG_FEE").first()

    if not member or not savings or savings.balance < amount:
        flash("Invalid member or insufficient savings", "danger")
        return redirect(request.url)

    txn_no = f"TXN{uuid.uuid4().hex[:10].upper()}"
    txn_date = datetime.now()

    # Debit member savings
    savings.balance -= amount
    txn1 = Transaction(
        txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
        member_no=member_no,
        account_no=savings.account_number,
        gl_account='SAVINGS',
        tran_type='SAVINGS',
        debit_amount=amount,
        credit_amount=Decimal('0'),
        reference=txn_no,
        narration=narration,
        bank_txn_date=txn_date,
        posted_by=current_user.username,
        running_balance=savings.balance,
        created_at=txn_date
    )

    # Credit registration fee income
    reg_fee.balance += amount
    txn2 = Transaction(
        txn_no=f"TXN{uuid.uuid4().hex[:10].upper()}",
        member_no="M000GL",
        account_no=reg_fee.account_number,
        gl_account='REGFEE',
        tran_type='INCOME',
        debit_amount=Decimal('0'),
        credit_amount=amount,
        reference=txn_no,
        narration=f"{narration} - {member_no}",
        bank_txn_date=txn_date,
        posted_by=current_user.username,
        running_balance=reg_fee.balance,
        created_at=txn_date
    )

    db.session.add_all([txn1, txn2])
    db.session.commit()

    flash(f"KES {amount:,.2f} membership fee charged to {member_no}", "success")
    return redirect(url_for("admin.charge_membership_fee"))

##GUARATORS VIEW
@admin_bp.route('/member-guarantees', methods=['GET', 'POST'])
@login_required
def member_guarantees():
    member_no = None
    guarantees = []
    total_guaranteed = 0

    if request.method == 'POST':
        member_no = request.form.get('member_no').strip()

        sql = text("""
            SELECT 
                lg.loan_no,
                lg.member_no AS borrower_no,
                lg.amount_guaranteed,
                m.name AS borrower_name
            FROM loan_guarantors lg
            LEFT JOIN members m ON m.member_no = lg.member_no
            WHERE lg.guarantor_no = :member_no
        """)

        guarantees = db.session.execute(
            sql, {"member_no": member_no}
        ).fetchall()

        total_guaranteed = sum(
            g.amount_guaranteed for g in guarantees
        )

    return render_template(
        'admin/member_guarantees.html',
        member_no=member_no,
        guarantees=guarantees,
        total_guaranteed=total_guaranteed
    )


@admin_bp.route('/loan-guarantors/<loan_no>')
@login_required
def loan_guarantors(loan_no):

    sql = text("""
        SELECT 
            lg.guarantor_no,
            m.name,
            lg.amount_guaranteed
        FROM loan_guarantors lg
        LEFT JOIN members m ON m.member_no = lg.guarantor_no
        WHERE lg.loan_no = :loan_no
    """)

    guarantors = db.session.execute(
        sql, {"loan_no": loan_no}
    ).fetchall()

    return render_template(
        'admin/loan_guarantors.html',
        guarantors=guarantors,
        loan_no=loan_no
    )

@admin_bp.route('/active-loan-guarantors', methods=['GET', 'POST'])
@login_required
def active_loan_guarantors():

    member_no = None
    loan = None
    guarantors = []
    total_guaranteed = 0

    if request.method == 'POST':
        member_no = request.form.get('member_no').strip()

        # 1️⃣ Get active loan for member
        loan_sql = text("""
            SELECT loan_no, loan_amount, balance
            FROM loans
            WHERE member_no = :member_no
              AND balance > 0
            ORDER BY id DESC
            LIMIT 1
        """)

        loan = db.session.execute(
            loan_sql, {"member_no": member_no}
        ).fetchone()

        # 2️⃣ If loan exists, get guarantors
        if loan:
            guarantor_sql = text("""
            SELECT 
                lg.guarantor_no,
                m.name,
                m.phone,
                lg.amount_guaranteed
            FROM loan_guarantors lg
            LEFT JOIN members m 
                   ON m.member_no = lg.guarantor_no
            WHERE lg.loan_no = :loan_no
            """)


            guarantors = db.session.execute(
                guarantor_sql, {"loan_no": loan.loan_no}
            ).fetchall()

            total_guaranteed = sum(
                g.amount_guaranteed for g in guarantors
            )

    return render_template(
        'admin/active_loan_guarantors.html',
        member_no=member_no,
        loan=loan,
        guarantors=guarantors,
        total_guaranteed=total_guaranteed
    )
    
##loan statement
from flask import render_template, request, flash
from flask_login import login_required
from sqlalchemy import text
from sacco_app.models import Member
from sacco_app.extensions import db


@admin_bp.route('/loan-statement_new', methods=['GET', 'POST'])
@login_required
def loan_statement_new():
    member = None
    loan = None
    schedules = []
    totals = {
        "principal_due": 0,
        "interest_due": 0,
        "principal_paid": 0,
        "interest_paid": 0
    }
    arrears_principal = 0
    arrears_interest = 0

    if request.method == 'POST':
        member_no = request.form.get('member_no')

        # 1️⃣ Get MEMBER (MODEL – important for base.html)
        member = Member.query.filter_by(member_no=member_no).first()

        if not member:
            flash("Member not found", "danger")
            return render_template("admin/loan_statement_form_new.html")

        # 2️⃣ Get ACTIVE LOAN
        loan = db.session.execute(text("""
            SELECT *
            FROM loans
            WHERE member_no = :member_no
              AND status = 'Active'
            ORDER BY created_at DESC
            LIMIT 1
        """), {"member_no": member_no}).fetchone()

        if not loan:
            flash("This member has no active loan", "warning")
            return render_template(
                "admin/loan_statement_form_new.html",
                member=member
            )

        # 3️⃣ Get LOAN SCHEDULE
        schedules = db.session.execute(text("""
            SELECT
                installment_no,
                due_date,
                principal_due,
                interest_due,
                principal_paid,
                interest_paid,
                principal_balance,
                status
            FROM loan_schedules
            WHERE loan_no = :loan_no
            ORDER BY installment_no ASC
        """), {"loan_no": loan.loan_no}).fetchall()

        # 4️⃣ Totals & arrears calculation
        for s in schedules:
            totals["principal_due"] += s.principal_due or 0
            totals["interest_due"] += s.interest_due or 0
            totals["principal_paid"] += s.principal_paid or 0
            totals["interest_paid"] += s.interest_paid or 0

            arrears_principal += max(0, (s.principal_due or 0) - (s.principal_paid or 0))
            arrears_interest += max(0, (s.interest_due or 0) - (s.interest_paid or 0))

    return render_template(
        "admin/loan_statement_form_new.html",
        member=member,
        loan=loan,
        schedules=schedules,
        totals=totals,
        arrears_principal=arrears_principal,
        arrears_interest=arrears_interest
    )

@admin_bp.route('/loan-statement-pdf-new', methods=['GET', 'POST'])
@login_required
def loan_statement_pdf_new():
    """
    Generates a professional SACCO loan statement PDF
    using loans + loan_schedules tables.
    """

    from flask import current_app, send_file, request, flash, redirect, url_for
    from sacco_app.models import Member
    from sacco_app.extensions import db
    from sqlalchemy import text
    from decimal import Decimal
    from io import BytesIO
    from datetime import datetime, date
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import cm
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer, Image
    )
    from reportlab.lib.enums import TA_LEFT, TA_CENTER

    # ---------------- Parameters ----------------
    member_no = (request.values.get('member_no') or '').strip()
    today = date.today()

    if not member_no:
        flash("Member number is required.", "warning")
        return redirect(url_for('admin.loan_statement_new'))

    # ---------------- Member ----------------
    member = Member.query.filter_by(member_no=member_no).first()
    if not member:
        flash("Member not found.", "danger")
        return redirect(url_for('admin.loan_statement_new'))

    # ---------------- Loan ----------------
    loan = db.session.execute(text("""
        SELECT *
        FROM loans
        WHERE member_no = :member_no
          AND status = 'Active'
        ORDER BY created_at DESC
        LIMIT 1
    """), {"member_no": member_no}).fetchone()

    if not loan:
        flash("No active loan found for this member.", "warning")
        return redirect(url_for('admin.loan_statement_new'))

    # ---------------- Loan Schedules ----------------
    schedules = db.session.execute(text("""
        SELECT
            installment_no,
            due_date,
            principal_due,
            interest_due,
            principal_paid,
            interest_paid,
            principal_balance,
            status
        FROM loan_schedules
        WHERE loan_no = :loan_no
        ORDER BY installment_no ASC
    """), {"loan_no": loan.loan_no}).fetchall()

    # ---------------- Totals ----------------
    principal_amount = Decimal(loan.loan_amount or 0)
    total_principal_paid = sum(Decimal(s.principal_paid or 0) for s in schedules)
    total_interest_paid = sum(Decimal(s.interest_paid or 0) for s in schedules)
    outstanding_balance = Decimal(loan.balance or 0)

    # ---------------- PDF Setup ----------------
    buffer = BytesIO()
    filename = f"LOAN_{loan.loan_no}.pdf"

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=1.5 * cm,
        rightMargin=1.5 * cm,
        topMargin=2 * cm,
        bottomMargin=2 * cm
    )

    styles = getSampleStyleSheet()
    header_style = ParagraphStyle(
        "header", fontSize=14, leading=18,
        alignment=TA_LEFT, textColor=colors.HexColor("#002060")
    )
    sub_style = ParagraphStyle(
        "sub", fontSize=10, textColor=colors.gray, spaceAfter=4
    )

    story = []

    # ---------------- Header ----------------
    logo_path = current_app.root_path + "/static/img/logo.png"
    try:
        logo = Image(logo_path, width=3 * cm, height=3 * cm)
    except Exception:
        logo = Paragraph("<b>SACCO LOGO</b>", styles["Normal"])

    header_info = [
        [Paragraph("<b><u>PCEA CHAIRETE SACCO LTD</u></b>",
                   ParagraphStyle("sacco", fontSize=14, textColor=colors.HexColor("#002060")))],
        [Paragraph(f"<b>Member:</b> {member.name} ({member.member_no})", sub_style)],
        [Paragraph(f"<b>Loan No:</b> {loan.loan_no}", sub_style)],
        [Paragraph(
            f"<b>Disbursed:</b> {loan.disbursed_date.strftime('%Y-%m-%d')} | "
            f"<b>Type:</b> {loan.loan_type}",
            sub_style
        )],
    ]

    header_table = Table(
        [[logo, Table(header_info, colWidths=[11 * cm])]],
        colWidths=[3 * cm, 12 * cm]
    )
    header_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))

    story.append(header_table)
    story.append(Spacer(1, 10))

    # ---------------- Title ----------------
    story.append(Paragraph("<b>Loan Statement</b>", ParagraphStyle(
        "title", fontSize=12, alignment=TA_CENTER, textColor=colors.HexColor("#002060")
    )))
    story.append(Spacer(1, 12))

    # ---------------- Summary ----------------
    summary_data = [
        ["Principal Amount", f"KSh {principal_amount:,.2f}"],
        ["Total Principal Paid", f"KSh {total_principal_paid:,.2f}"],
        ["Total Interest Paid", f"KSh {total_interest_paid:,.2f}"],
        ["Total Paid (Principal + Interest)", f"KSh {(total_principal_paid + total_interest_paid):,.2f}"],
        ["Outstanding Balance", f"KSh {outstanding_balance:,.2f}"],
    ]

    summary_table = Table(summary_data, colWidths=[8 * cm, 6 * cm])
    summary_table.setStyle(TableStyle([
        ('GRID', (0, 0), (-1, -1), 0.25, colors.grey),
        ('ALIGN', (1, 0), (-1, -1), 'RIGHT'),
        ('BACKGROUND', (0, 0), (-1, 0), colors.whitesmoke),
    ]))
    story.append(summary_table)
    story.append(Spacer(1, 12))

    # ---------------- Schedule Table ----------------
    data = [[
        "No", "Due Date",
        "Principal Due", "Interest Due",
        "Principal Paid", "Interest Paid",
        "Balance", "Status"
    ]]

    if not schedules:
        data.append(["", "No installments found", "", "", "", "", "", ""])
    else:
        for s in schedules:
            data.append([
                s.installment_no,
                s.due_date.strftime("%Y-%m-%d"),
                f"{Decimal(s.principal_due or 0):,.2f}",
                f"{Decimal(s.interest_due or 0):,.2f}",
                f"{Decimal(s.principal_paid or 0):,.2f}",
                f"{Decimal(s.interest_paid or 0):,.2f}",
                f"{Decimal(s.principal_balance or 0):,.2f}",
                s.status
            ])

    schedule_table = Table(
        data,
        colWidths=[1.2*cm, 2.5*cm, 2.6*cm, 2.6*cm, 2.6*cm, 2.6*cm, 2.8*cm, 2.0*cm],
        repeatRows=1
    )
    schedule_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
        ('FONT', (0, 0), (-1, 0), 'Helvetica-Bold', 9),
        ('FONT', (0, 1), (-1, -1), 'Helvetica', 9),
        ('GRID', (0, 0), (-1, -1), 0.25, colors.grey),
        ('ALIGN', (2, 1), (-2, -1), 'RIGHT'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.whitesmoke, colors.white]),
    ]))

    story.append(schedule_table)
    story.append(Spacer(1, 20))

    # ---------------- Footer ----------------
    def add_footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.grey)
        canvas.drawRightString(
            A4[0] - 1.5 * cm, 1.2 * cm,
            f"Generated on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | Page {canvas.getPageNumber()}"
        )
        canvas.restoreState()

    doc.build(story, onFirstPage=add_footer, onLaterPages=add_footer)

    buffer.seek(0)
    return send_file(
        buffer,
        as_attachment=True,
        download_name=filename,
        mimetype="application/pdf"
    )


##MONTHLY BALANCE FOR MEMBERS
import re
import calendar
from flask import request, redirect, url_for, flash
from sqlalchemy import text

@admin_bp.route("/run-month-end", methods=["POST"])
@login_required
def run_month_end():

    year = int(request.form.get("year"))
    month = int(request.form.get("month"))
    export_excel = request.form.get("export_excel")

    try:
        # 🔥 Run month-end function
        db.session.execute(
            text("SELECT generate_all_members_monthly_balance(:year, :month)"),
            {"year": year, "month": month}
        )
        db.session.commit()

        month_name = calendar.month_name[month]

        # ✅ Export if requested
        if export_excel:
            flash(f"✅ {month_name} {year} processed successfully.", "success")
            return redirect(url_for("admin.export_monthly_balances", year=year, month=month))

        flash(f"✅ Month-end completed for {month_name} {year}", "success")

    except Exception as e:
        db.session.rollback()

        error_msg = str(e)

        # 🔥 Handle "previous month not processed"
        if "Previous month" in error_msg:

            match = re.search(r'Previous month \((\d+)\).*month (\d+)/(\d+)', error_msg)

            if match:
                prev_month = int(match.group(1))
                curr_month = int(match.group(2))
                err_year = int(match.group(3))

                prev_month_name = calendar.month_name[prev_month]
                curr_month_name = calendar.month_name[curr_month]

                flash(
                    f"❌ Cannot run {curr_month_name} {err_year}. "
                    f"Please run {prev_month_name} {err_year} first.",
                    "danger"
                )
            else:
                flash("❌ Please run the previous month first.", "danger")

        else:
            # 🔥 Generic fallback (cleaned)
            flash("❌ Month-end failed. Please contact admin or check logs.", "danger")

    return redirect(url_for("admin.monthly_balances"))
    
### export to excel

@admin_bp.route("/export-monthly-balances")
@login_required
def export_monthly_balances():

    year = request.args.get("year", type=int)
    month = request.args.get("month", type=int)

    import pandas as pd
    from io import BytesIO
    from flask import send_file

    result = db.session.execute(text("""
        
        SELECT member_no, month,year,opening_balance_savings,opening_balance_loan,deposits,loan_paid, interest_paid,
        deposits+loan_paid+interest_paid as banked_total, closing_balance_savings,closing_balance_loan   FROM member_monthly_balances
       
        WHERE year = :year AND month = :month
        ORDER BY member_no
    """), {"year": year, "month": month})

    df = pd.DataFrame(result.fetchall(), columns=result.keys())

    output = BytesIO()
    df.to_excel(output, index=False)
    output.seek(0)

    return send_file(
        output,
        download_name=f"monthly_balances_{year}_{month}.xlsx",
        as_attachment=True
    )
    
from sqlalchemy import desc
@admin_bp.route("/monthly-balances")
@login_required
def monthly_balances():

    page = request.args.get("page", 1, type=int)
    per_page = 20

    # Optional filters
    year = request.args.get("year", type=int)
    month = request.args.get("month", type=int)

    # Month names for Jinja
    month_names = {
        1: "January",
        2: "February",
        3: "March",
        4: "April",
        5: "May",
        6: "June",
        7: "July",
        8: "August",
        9: "September",
        10: "October",
        11: "November",
        12: "December"
    }

    query = MemberMonthlyBalance.query.join(Member)

    # --------------------------------------------------
    # FILTER SELECTED
    # --------------------------------------------------

    if year and month:

        query = query.filter(
            MemberMonthlyBalance.year == year,
            MemberMonthlyBalance.month == month
        )

    # --------------------------------------------------
    # NO FILTER - USE LATEST PROCESSED MONTH
    # --------------------------------------------------

    else:

        latest = MemberMonthlyBalance.query.order_by(
            MemberMonthlyBalance.year.desc(),
            MemberMonthlyBalance.month.desc()
        ).first()

        if latest:

            year = latest.year
            month = latest.month

            query = query.filter(
                MemberMonthlyBalance.year == year,
                MemberMonthlyBalance.month == month
            )

        else:

            return render_template(
                "admin/monthly_balances.html",
                balances=[],
                pagination=None,
                year=None,
                month=None,
                month_name=None,
                month_names=month_names
            )

    # --------------------------------------------------
    # PAGINATION
    # --------------------------------------------------

    pagination = query.order_by(
        Member.member_no
    ).paginate(
        page=page,
        per_page=per_page,
        error_out=False
    )

    # Current month name
    month_name = month_names.get(month)

    return render_template(
        "admin/monthly_balances.html",
        balances=pagination.items,
        pagination=pagination,
        year=year,
        month=month,
        month_name=month_name,
        month_names=month_names
    )
    
##LOAN VIEW ONLY MONTHLY
from decimal import Decimal
import calendar

from flask import request, render_template
from flask_login import login_required

from sqlalchemy import func

from sacco_app.extensions import db
from sacco_app.models.monthly_balance import MemberMonthlyBalance
from sacco_app.models.member import Member

@admin_bp.route("/loan-balances")
@login_required
def loan_balances():

    import calendar

    # ============================================================
    # SELECTED PERIOD
    # ============================================================

    year = request.args.get("year", type=int)
    month = request.args.get("month", type=int)

    # If no period selected, use latest processed month
    if not year or not month:

        latest = (
            MemberMonthlyBalance.query
            .order_by(
                MemberMonthlyBalance.year.desc(),
                MemberMonthlyBalance.month.desc()
            )
            .first()
        )

        if latest:
            year = latest.year
            month = latest.month
        else:
            year = datetime.now().year
            month = datetime.now().month

    month_name = calendar.month_name[month]

    # ============================================================
    # LOAN MEMBERS
    #
    # A member is considered to have an outstanding loan when
    # closing_balance_loan > 0 for the selected month.
    # ============================================================

    loans = (
        MemberMonthlyBalance.query
        .join(
            Member,
            Member.member_no == MemberMonthlyBalance.member_no
        )
        .filter(
            MemberMonthlyBalance.year == year,
            MemberMonthlyBalance.month == month,
            MemberMonthlyBalance.closing_balance_loan > 0
        )
        .order_by(
            MemberMonthlyBalance.closing_balance_loan.desc()
        )
        .all()
    )

    # ============================================================
    # TOTALS
    # ============================================================

    members_with_loans = len(loans)

    # ------------------------------------------------------------
    # Outstanding Principal
    # ------------------------------------------------------------

    outstanding_principal = sum(
        (row.closing_balance_loan or 0)
        for row in loans
    )

    # ------------------------------------------------------------
    # Principal Due
    # ------------------------------------------------------------

    principal_due = sum(
        (row.principal_due or 0)
        for row in loans
    )

    # ------------------------------------------------------------
    # Principal Paid
    # ------------------------------------------------------------

    principal_paid = sum(
        (row.loan_paid or 0)
        for row in loans
    )

    # ------------------------------------------------------------
    # Principal Arrears
    # ------------------------------------------------------------

    principal_arrears = sum(
        (row.principal_arrears or 0)
        for row in loans
    )

    # ------------------------------------------------------------
    # Interest Due
    # ------------------------------------------------------------

    interest_due = sum(
        (row.interest_due or 0)
        for row in loans
    )

    # ------------------------------------------------------------
    # Interest Paid
    # ------------------------------------------------------------

    interest_paid = sum(
        (row.interest_paid or 0)
        for row in loans
    )

    # ------------------------------------------------------------
    # Interest Accrued
    # ------------------------------------------------------------

    interest_accrued = sum(
        (row.interest_accrued or 0)
        for row in loans
    )

    # ------------------------------------------------------------
    # Loan Disbursed
    # ------------------------------------------------------------

    loan_disbursed = sum(
        (row.loan_disbursed or 0)
        for row in loans
    )

    # ============================================================
    # RENDER
    # ============================================================

    return render_template(
        "admin/loan_balances.html",

        loans=loans,

        year=year,
        month=month,
        month_name=month_name,

        # --------------------------------------------------------
        # Summary cards
        # --------------------------------------------------------

        members_with_loans=members_with_loans,

        outstanding_principal=outstanding_principal,

        principal_due=principal_due,

        principal_paid=principal_paid,

        principal_arrears=principal_arrears,

        loan_disbursed=loan_disbursed,

        # --------------------------------------------------------
        # Interest
        # --------------------------------------------------------

        interest_accrued=interest_accrued,

        interest_due=interest_due,

        interest_paid=interest_paid
    )


@admin_bp.route("/monthly-balances/filter")
@login_required
def monthly_balances_filter():

    year = request.args.get("year", type=int)
    month = request.args.get("month", type=int)

    return redirect(url_for(
        "admin.monthly_balances",
        year=year,
        month=month
    ))

@admin_bp.route("/member-balance/<member_no>")
@login_required
def member_balance(member_no):

    page = request.args.get("page", 1, type=int)
    per_page = 12  # 12 months per page (1 year)

    member = Member.query.filter_by(member_no=member_no).first_or_404()

    pagination = MemberMonthlyBalance.query.filter_by(
        member_no=member_no
    ).order_by(
        MemberMonthlyBalance.year.desc(),
        MemberMonthlyBalance.month.desc()
    ).paginate(
        page=page,
        per_page=per_page,
        error_out=False
    )

    return render_template(
        "admin/member_balance.html",
        member=member,
        balances=pagination.items,
        pagination=pagination
    )




from datetime import date
from sqlalchemy import func

from sacco_app.extensions import db
from sacco_app.models.member import Member
from sacco_app.models import Transaction
from sacco_app.models.monthly_balance import MemberMonthlyBalance
from sqlalchemy import text

SAVINGS_GL = ("SAVINGS", "LIABILITY")


def rebuild_monthly_balances(start_year=2019, end_year=2025):
    print("⚠️ Truncating member_monthly_balances...")
    db.session.execute(
        text("TRUNCATE TABLE member_monthly_balances RESTART IDENTITY CASCADE"))
    db.session.commit()

    members = Member.query.all()

    for year in range(start_year, end_year + 1):
        for month in range(1, 13):
            start_date = date(year, month, 6)
            end_date = date(year + (month == 12), (month % 12) + 1, 1)

            print(f"Processing {year}-{month:02d}...")

            for member in members:
                # 🔹 Get latest previous balance (not strictly previous month)
                opening_balance = get_opening_balance(member, start_date)


                # 🔹 Deposits (credit to SAVINGS)
                deposits = db.session.query(
                    func.coalesce(func.sum(Transaction.credit_amount), 0)
                ).filter(
                    Transaction.member_no == member.member_no,
                    Transaction.gl_account.in_(SAVINGS_GL),
                    Transaction.credit_amount > 0,
                    Transaction.bank_txn_date >= start_date,
                    Transaction.bank_txn_date < end_date
                ).scalar()

                # 🔹 Withdrawals (debit from SAVINGS)
                withdrawals = db.session.query(
                    func.coalesce(func.sum(Transaction.debit_amount), 0)
                ).filter(
                    Transaction.member_no == member.member_no,
                    Transaction.gl_account.in_(SAVINGS_GL),
                    Transaction.debit_amount > 0,
                    Transaction.bank_txn_date >= start_date,
                    Transaction.bank_txn_date < end_date
                ).scalar()


                closing_balance = opening_balance + deposits - withdrawals

                record = MemberMonthlyBalance(
                    member_id=member.id,
                    year=year,
                    month=month,
                    opening_balance=opening_balance,
                    deposits=deposits,
                    withdrawals=withdrawals,
                    closing_balance=closing_balance
                )

                db.session.add(record)

            db.session.commit()

    print("✅ Monthly balances rebuild completed successfully.")

## LOANS BALANCES ADJUSTMENTS
@admin_bp.route('/loans/adjustment', methods=['GET', 'POST'])
@login_required
def loan_adjustment_page():

    loans = []
    member = None
    member_no = None

    if request.method == 'POST':

        member_no = request.form.get('member_no').strip()

        member = Member.query.filter_by(member_no=member_no).first()

        if not member:
            flash("Member not found.", "danger")
        else:
            loans = Loan.query.filter(
                Loan.member_no == member_no,
                Loan.status.in_(["Active", "Disbursed"]),
                Loan.balance > 0
            ).all()

            if not loans:
                flash("No active loans for this member.", "warning")

    return render_template(
        "admin/loan_adjustment_modal.html",
        loans=loans,
        member=member,
        member_no=member_no
    )
"""Loan Adjustment Route – posts increase/decrease adjustments with GL entries."""

from decimal import Decimal
from datetime import datetime
import uuid
from sacco_app.models.loan_adjustment import LoanAdjustment

@admin_bp.route('/loans/adjust', methods=['POST'])
@login_required
def adjust_loan():

    try:
        # ---------------- INPUTS ----------------
        loan_no = request.form.get('loan_no')
        adjustment_type = request.form.get('adjustment_type')  # increase / decrease
        amount = Decimal(request.form.get('amount')).quantize(Decimal('0.01'))
        narration = request.form.get('narration')

        if not loan_no or amount <= 0:
            flash("Invalid adjustment input.", "danger")
            return redirect(request.referrer)

        # ---------------- FETCH LOAN ----------------
        loan = Loan.query.filter_by(loan_no=loan_no).first()

        if not loan:
            flash("Loan not found.", "danger")
            return redirect(request.referrer)

        if loan.status not in ["Active", "Disbursed"]:
            flash("Only active loans can be adjusted.", "danger")
            return redirect(request.referrer)

        # ---------------- ACCOUNTS ----------------
        loan_acct = SaccoAccount.query.filter_by(
            account_number=loan.loan_account
        ).first()

        gl_loan_control = SaccoAccount.query.filter_by(
            account_number='M000GL_LOAN'
        ).first()

        gl_adjustment = SaccoAccount.query.filter_by(
            account_number='M000GL_LOAN_ADJ'
        ).first()

        if not all([loan_acct, gl_loan_control, gl_adjustment]):
            flash("Missing GL accounts for adjustment.", "danger")
            return redirect(request.referrer)

        # ---------------- VALIDATIONS ----------------
        if adjustment_type == "decrease" and loan.balance < amount:
            flash("Adjustment exceeds loan balance.", "danger")
            return redirect(request.referrer)

        # ---------------- TXN REF ----------------
        txn_ref = f"ADJ{uuid.uuid4().hex[:10].upper()}"

        # ---------------- APPLY ADJUSTMENT ----------------
        if adjustment_type == "increase":

            loan.balance += amount
            loan_acct.balance += amount
            gl_loan_control.balance += amount
            gl_adjustment.balance += amount

            dr_account = loan.loan_account
            cr_account = gl_adjustment.account_number

        else:  # decrease

            loan.balance -= amount
            loan_acct.balance -= amount
            gl_loan_control.balance -= amount
            gl_adjustment.balance -= amount
            loan_acct_balance =loan_acct.balance
            gl_loan_control_balance = gl_loan_control.balance 

            dr_account = gl_adjustment.account_number
            cr_account = loan.loan_account

        # ---------------- RECORD TRANSACTION ----------------
        txn = Transaction(
            txn_no=f"ADJ{uuid.uuid4().hex[:10].upper()}",
            reference=txn_ref,
            member_no=loan.member_no,
            account_no=loan.loan_account,
            gl_account="MEMBER_LOAN",
            tran_type="LOAN_ADJST",
            debit_amount=amount,    
            credit_amount=Decimal('0'),            
            narration=narration,
            bank_txn_date=datetime.now(),
            running_balance=loan_acct.balance,
            posted_by=current_user.id,
            created_at=datetime.now()
        )

        db.session.add(txn)
        
        txn = Transaction(
            txn_no=f"ADJ{uuid.uuid4().hex[:10].upper()}",
            reference=txn_ref,
            member_no="M000GL",
            account_no=gl_loan_control.account_number,
            gl_account="LOAN_CONTROL",
            tran_type="ASSET",
            debit_amount=Decimal('0'),    
            credit_amount=amount,            
            narration=f"Loan adjustment{loan.member_no}",
            bank_txn_date=datetime.now(),
            running_balance=gl_loan_control.balance,
            posted_by=current_user.id,
            created_at=datetime.now()
        )

        db.session.add(txn)
        
        
        # ---------------- OPTIONAL: SAVE ADJUSTMENT LOG ----------------
        adjustment = LoanAdjustment(
            loan_no=loan.loan_no,
            member_no=loan.member.member_no,
            amount=amount,
            adjustment_type=adjustment_type,
            narration=narration,
            created_by=current_user.id
        )

        db.session.add(adjustment)

        db.session.commit()

        flash(f"Loan adjustment posted successfully ({txn_ref})", "success")
        return redirect(url_for('admin.loan_adjustment_page'))
    except Exception as e:
        db.session.rollback()
        import traceback; traceback.print_exc()
        flash(f"Loan adjustment failed: {str(e)}", "danger")
        return redirect(request.referrer)
        
        
## loan application by member
from flask import request, render_template, redirect, url_for, flash
from decimal import Decimal
import uuid

@admin_bp.route('/apply-loan', methods=['GET', 'POST'])
@login_required
def apply_loan_page():
    form = LoanApplicationForm()

    # =========================
    # HANDLE POST ONLY
    # =========================
    if request.method == 'POST':
        print("LOAN SUBMIT HIT")
        member_no = form.member_no.data
        amount = Decimal(form.loan_amount.data or 0)
        period = form.loan_period.data

        # =========================
        # GET MEMBER SAVINGS
        # =========================
        savings_acc = SaccoAccount.query.filter_by(
            member_no=member_no,
            account_type='SAVINGS'
        ).first()

        savings_balance = Decimal(savings_acc.balance if savings_acc else 0)

        # =========================
        # VALIDATIONS
        # =========================
        if amount <= 0:
            flash("Loan amount is required", "danger")
            return redirect(url_for('admin.apply_loan_page'))

        if amount > (savings_balance * 3):
            flash("Loan exceeds 3 times member savings", "danger")
            return redirect(url_for('admin.apply_loan_page'))

        # =========================
        # COLLECT GUARANTORS
        # =========================
        guarantors_data = []
        total_guarantee = Decimal(0)

        for key in request.form:
            if "guarantors-" in key and "-member_no" in key:
                index = key.split("-")[1]

                g_member_no = request.form.get(f"guarantors-{index}-member_no")
                g_amount = request.form.get(f"guarantors-{index}-amount_guaranteed")

                if g_member_no and g_amount:
                    amt = Decimal(g_amount)

                    guarantors_data.append({
                        "member_no": g_member_no,
                        "amount_guaranteed": amt
                    })

                    total_guarantee += amt

        if total_guarantee < amount:
            flash("Total guarantee must cover loan amount", "danger")
            return redirect(url_for('admin.apply_loan_page'))

        # =========================
        # SAVE LOAN APPLICATION
        # =========================
        loan_app = LoanApplication(
            member_no=member_no,
            amount=amount,
            period=period,
            status='PENDING_GUARANTORS'
        )

        db.session.add(loan_app)
        db.session.flush()

        # =========================
        # SAVE GUARANTORS + LINKS
        # =========================
        for g in guarantors_data:
            guarantor = LoanGuarantor(
                guarantor_no=g['member_no'],
                member_no=member_no,
                application_id=loan_app.id,
                amount_guaranteed=g['amount_guaranteed'],
                token=str(uuid.uuid4())
            )

            db.session.add(guarantor)
            db.session.flush()

            approval_link = url_for('admin.approve_guarantor', token=guarantor.token,
            _external=True)

            guarantor_member = Member.query.filter_by( member_no=g['member_no']).first()

            if guarantor_member and guarantor_member.phone:
                send_sms(
                    guarantor_member.phone,
                    f"CHAIRETE SACCO: You have been requested to guarantee KES {g['amount_guaranteed']}. Click link to Approve: {approval_link}"
                )
        db.session.commit()
        member = Member.query.filter_by(member_no=member_no).first()
        if member and member.phone:
            send_sms(
            member.phone,
            f"Your loan application of KES {amount} has been received and sent to guarantors."
            )

        return redirect(url_for('admin.apply_loan_page'))

    # =========================
    # GET REQUEST
    # =========================
    return render_template('admin/loan_application.html', form=form)
from sacco_app.models import Member

from flask import request, render_template, session, redirect, url_for, flash
from datetime import datetime
import uuid


@admin_bp.route('/guarantor/approve/<token>', methods=['GET', 'POST'])
def approve_guarantor(token):

    guarantor = LoanGuarantor.query.filter_by(token=token).first_or_404()
    loan_app = LoanApplication.query.get_or_404(guarantor.application_id)

    applicant = Member.query.filter_by(
        member_no=loan_app.member_no
    ).first()

    guarantor_member = Member.query.filter_by(
        member_no=guarantor.guarantor_no
    ).first()

    # =====================================================
    # STEP 1: VERIFY MEMBER NUMBER BEFORE APPROVAL PAGE
    # =====================================================
    verified_key = f"guarantor_verified_{token}"

    if not session.get(verified_key):

        if request.method == 'POST':

            entered_no = request.form.get("member_no", "").strip().upper()

            if entered_no != guarantor.guarantor_no.upper():
                flash("Wrong member number.", "danger")

            else:
                import random

                otp = str(random.randint(10000, 99999))

                session[f"otp_{token}"] = otp
                session[f"member_ok_{token}"] = True
                # -----------------------------------
                # SEND OTP TO GUARANTOR PHONE
                # -----------------------------------
                if guarantor_member and guarantor_member.phone:

                    result = send_sms(
                        guarantor_member.phone,
                        f"CHAIRETE SACCO OTP TO ACCEPT GUARANTOR: {otp}"
                    )


                print("OTP:", otp)   # testing for now

                flash("OTP sent to your registered phone.", "success")

                return redirect(
                    url_for(
                        'admin.verify_guarantor_otp',
                        token=token
                    )
                )

        return render_template(
            'admin/guarantor_verify.html',
            guarantor=guarantor,
            applicant=applicant,
            loan_app=loan_app
        )

    # =====================================================
    # STEP 2: APPROVE / REJECT PAGE
    # =====================================================
    if request.method == 'POST':

        action = request.form.get('action')

        # prevent repeat response
        if guarantor.approved or guarantor.rejected:
            return "You already responded."

        # ------------------------
        # APPROVE / REJECT
        # ------------------------
        if action == 'approve':
            guarantor.approved = True
            guarantor.approved_at = datetime.utcnow()

        elif action == 'reject':
            guarantor.rejected = True
            loan_app.status = "REJECTED"
            db.session.commit()

            return render_template(
                'admin/guarantor_done.html',
                message="Loan request rejected successfully.",
                status="danger"
            )

        db.session.commit()

        # ------------------------
        # CHECK ALL GUARANTORS
        # ------------------------
        total = LoanGuarantor.query.filter_by(
            application_id=loan_app.id
        ).count()

        approved = LoanGuarantor.query.filter_by(
            application_id=loan_app.id,
            approved=True
        ).count()

        print("TOTAL:", total)
        print("APPROVED:", approved)

        # ------------------------
        # MOVE TO COMMITTEE
        # ------------------------
        # =====================================================
        # AFTER ALL GUARANTORS APPROVE
        # MOVE APPLICATION TO COMMITTEE
        # =====================================================

        if approved == total and total > 0:

            print("ALL GUARANTORS APPROVED")

            # ---------------------------------
            # UPDATE LOAN STATUS
            # ---------------------------------
            loan_app.status = "PENDING_CREDIT_COMMITTEE"
            db.session.commit()

            # ---------------------------------
            # PREVENT DUPLICATE COMMITTEE LINKS
            # ---------------------------------
            existing = CreditCommitteeApproval.query.filter_by(
                application_id=loan_app.id
            ).count()

            if existing == 0:

                # ---------------------------------
                # GET ACTIVE COMMITTEE MEMBERS
                # ---------------------------------
                committee_members = CreditCommitteeMember.query.filter_by(
                    status="ACTIVE"  ).all()
                print("ACTIVE COMMITTEE COUNT:", len(committee_members))

                for cm in committee_members:

                    # create approval record
                    rec = CreditCommitteeApproval(
                        application_id=loan_app.id,
                        approver_member_no=cm.member_no,
                        approver_name=cm.name,
                        approver_role=cm.role,
                        token=str(uuid.uuid4()),
                        approved=False
                    )

                    db.session.add(rec)
                    db.session.flush()

                    # ---------------------------------
                    # GENERATE UNIQUE APPROVAL LINK
                    # ---------------------------------
                    link = url_for(
                        'admin.committee_approve',
                        token=rec.token,
                        _external=True
                    )

                    # ---------------------------------
                    # SEND SMS TO COMMITTEE MEMBER
                    # ---------------------------------
                    committee_user = Member.query.filter_by(
                        member_no=cm.member_no  ).first()
                    print("COMMITTEE:", cm.member_no)


                    if committee_user and committee_user.phone:

                        result = send_sms(
                            committee_user.phone,
                            f"CHAIRETE SACCO: Loan approval request. "
                            f"Role: {cm.role}. "
                            f"Open link: {link}"
                        )
                        
                        print("COMMITTEE SMS:", result)
                    else:
                        
                        print("NO PHONE FOUND")
                db.session.commit()

        return render_template(
            'admin/guarantor_done.html',
            message="Your response has been recorded successfully.",
            status="success"
        )

    # =====================================================
    # STEP 3: SHOW APPROVAL PAGE
    # =====================================================
    return render_template(
        'admin/guarantor_approval.html',
        guarantor=guarantor,
        loan_app=loan_app,
        applicant=applicant,
        guarantor_member=guarantor_member
    )
    
## OTP SENDING
@admin_bp.route('/guarantor/otp/<token>', methods=['GET', 'POST'])
def verify_guarantor_otp(token):

    if not session.get(f"member_ok_{token}"):
        return redirect(url_for('admin.approve_guarantor', token=token))

    if request.method == 'POST':

        entered = request.form.get("otp", "").strip()

        if entered == session.get(f"otp_{token}"):

            session[f"guarantor_verified_{token}"] = True

            session.pop(f"otp_{token}", None)

            flash("OTP verified successfully.", "success")

            return redirect(
                url_for(
                    'admin.approve_guarantor',
                    token=token
                )
            )

        flash("Invalid OTP.", "danger")

    return render_template(
        'admin/guarantor_otp.html'
    )

@admin_bp.route('/committee/approve/<token>', methods=['GET', 'POST'])
def committee_approve(token):

    # ==================================================
    # LOAD RECORDS
    # ==================================================
    approval = CreditCommitteeApproval.query.filter_by(
        token=token
    ).first_or_404()

    loan_app = LoanApplication.query.get_or_404(
        approval.application_id
    )

    committee_member = Member.query.filter_by(
        member_no=approval.approver_member_no
    ).first()

    verified_key = f"committee_verified_{token}"
    otp_key = f"committee_otp_{token}"

    # ==================================================
    # STEP 1: VERIFY MEMBER NUMBER + SEND OTP
    # ==================================================
    if not session.get(verified_key):

        if request.method == 'POST':

            entered_no = request.form.get(
                'member_no', ''
            ).strip().upper()

            if entered_no != approval.approver_member_no:
                flash("Wrong member number.", "danger")

            else:
                import random

                otp = str(random.randint(10000, 99999))

                session[otp_key] = otp
                session[f"committee_ok_{token}"] = True

                if committee_member and committee_member.phone:

                    result = send_sms(
                        committee_member.phone,
                        f"CHAIRETE SACCO OTP: {otp}"
                    )

                    print("COMMITTEE OTP:", result)

                flash("OTP sent to your phone.", "success")

                return redirect(
                    url_for(
                        'admin.committee_otp',
                        token=token
                    )
                )

        return render_template(
            'admin/committee_verify.html',
            approval=approval,
            loan_app=loan_app
        )

    # ==================================================
    # STEP 2: HANDLE APPROVE / REJECT
    # ==================================================
    if request.method == 'POST':

        action = request.form.get('action')

        if approval.approved:
            return "You already approved."

        if action == 'approve':

            approval.approved = True
            approval.approved_at = datetime.utcnow()

        elif action == 'reject':

            loan_app.status = "REJECTED"

        db.session.commit()

        # ----------------------------------------------
        # CHECK IF ALL COMMITTEE APPROVED
        # ----------------------------------------------
        total = CreditCommitteeApproval.query.filter_by(
            application_id=loan_app.id
        ).count()

        approved = CreditCommitteeApproval.query.filter_by(
            application_id=loan_app.id,
            approved=True
        ).count()

        if approved == total and total > 0:

            loan_app.status = "APPROVED"

            member = Member.query.filter_by(
                member_no=loan_app.member_no
            ).first()

            if member and member.phone:

                send_sms(
                    member.phone,
                    "Your loan has been approved and is awaiting disbursement."
                )

            db.session.commit()

        return render_template(
            'admin/committee_done.html',
            message="Committee decision recorded successfully.",
            status="success"
        )

    # ==================================================
    # STEP 3: PAGE DATA
    # ==================================================

    applicant = Member.query.filter_by(
        member_no=loan_app.member_no
    ).first()

    # ----------------------------------------------
    # SAVINGS
    # ----------------------------------------------
    savings_acc = SaccoAccount.query.filter_by(
        member_no=loan_app.member_no,
        account_type='SAVINGS'
    ).first()

    applicant_savings = float(
        savings_acc.balance
    ) if savings_acc else 0

    # ----------------------------------------------
    # GUARANTORS
    # ----------------------------------------------
    guarantor_rows = []

    rows = LoanGuarantor.query.filter_by(
        application_id=loan_app.id
    ).all()

    for g in rows:

        gm = Member.query.filter_by(
            member_no=g.guarantor_no
        ).first()

        g_acc = SaccoAccount.query.filter_by(
            member_no=g.guarantor_no,
            account_type='SAVINGS'
        ).first()

        guarantor_rows.append({
            "guarantor_no": g.guarantor_no,
            "name": gm.name if gm else g.guarantor_no,
            "savings": float(g_acc.balance) if g_acc else 0,
            "amount_guaranteed": float(g.amount_guaranteed),
            "approved": g.approved,
            "rejected": g.rejected
        })

    # ==================================================
    # SCORING
    # ==================================================
    requested = float(loan_app.amount)
    deposits = float(applicant_savings)

    active_loans = Loan.query.filter_by(
        member_no=loan_app.member_no,
        status='Active'
    ).all()

    existing_debt = sum(float(l.balance) for l in active_loans)

    debt_ratio = round(
        (existing_debt / deposits) * 100, 2
    ) if deposits > 0 else 100

    score = 0

    # deposits
    if deposits >= requested:
        score += 40
    elif deposits >= requested * 0.5:
        score += 25
    else:
        score += 10

    # guarantees
    total_guaranteed = sum(
        float(g["amount_guaranteed"])
        for g in guarantor_rows
    )

    if total_guaranteed >= requested:
        score += 30
    elif total_guaranteed >= requested * 0.75:
        score += 20
    else:
        score += 10

    # debt ratio
    if debt_ratio < 30:
        score += 20
    elif debt_ratio < 60:
        score += 10

    # period
    if loan_app.period <= 24:
        score += 10
    else:
        score += 5

    # risk flag
    if score >= 80:
        risk_flag = "GREEN"
    elif score >= 60:
        risk_flag = "AMBER"
    else:
        risk_flag = "RED"

    # ==================================================
    # SHOW APPROVAL PAGE
    # ==================================================
    return render_template(
        'admin/committee_approval.html',
        loan_app=loan_app,
        approval=approval,
        applicant=applicant,
        applicant_savings=applicant_savings,
        guarantors=guarantor_rows,
        debt_ratio=debt_ratio,
        score=score,
        risk_flag=risk_flag
    )

## coomittee approval OTP

@admin_bp.route('/committee/otp/<token>', methods=['GET', 'POST'])
def committee_otp(token):

    if not session.get(f"committee_ok_{token}"):
        return redirect(url_for('admin.committee_approve', token=token))

    if request.method == 'POST':

        entered = request.form.get("otp", "").strip()

        if entered == session.get(f"committee_otp_{token}"):

            session[f"committee_verified_{token}"] = True

            flash("OTP verified.", "success")

            return redirect(
                url_for(
                    'admin.committee_approve',
                    token=token
                )
            )

        flash("Invalid OTP.", "danger")

    return render_template(
        'admin/committee_otp.html'
    )
##generate loan bisbursment

def process_loan_disbursement(member_no, loan_amount, loan_period, loan_type, guarantors, user):

    # ---------------- MEMBER ----------------
    member = Member.query.filter_by(member_no=member_no).first()
    if not member:
        raise Exception("Member not found")

    savings_acc = SaccoAccount.query.filter_by(
        member_no=member_no,
        account_type='SAVINGS'
    ).first()

    if loan_amount > (savings_acc.balance * 3):
        raise Exception("Loan exceeds 3× savings")

    # ---------------- LOAN NUMBER ----------------
    last_loan = Loan.query.order_by(Loan.id.desc()).first()
    loan_no = f"LN{(last_loan.id + 1) if last_loan else 1:04d}"

    # ---------------- CREATE LOAN ----------------
    loan = Loan(
        loan_no=loan_no,
        member_no=member_no,
        loan_amount=loan_amount,
        loan_period=loan_period,
        balance=loan_amount,
        status='Active',
        disbursed_by=user.id,
        disbursed_date=datetime.now().date()
    )

    db.session.add(loan)
    db.session.flush()

    # ---------------- GUARANTORS ----------------
    for g in guarantors:
        db.session.add(LoanGuarantor(
            loan_no=loan_no,
            guarantor_no=g["member_no"],
            member_no=member_no,
            amount_guaranteed=g["amount_guaranteed"]
        ))

    # ---------------- SCHEDULE ----------------
    generate_schedule(loan)

    db.session.commit()

    return loan
    
    
## ADD COMMITEE MEMBER
@admin_bp.route('/committee-members')
@login_required
def committee_members():

    rows = CreditCommitteeMember.query.order_by(
        CreditCommitteeMember.status.desc(),
        CreditCommitteeMember.role.asc()
    ).all()

    return render_template(
        'admin/committee_members.html',
        rows=rows
    )


@admin_bp.route('/committee-members/add', methods=['GET', 'POST'])
@login_required
def add_committee_member():

    form = CommitteeMemberForm()

    if form.validate_on_submit():

        exists = CreditCommitteeMember.query.filter_by(
            member_no=form.member_no.data
        ).first()

        if exists:
            flash("Member already exists.", "danger")
            return redirect(request.url)

        rec = CreditCommitteeMember(
            member_no=form.member_no.data,
            name=form.name.data,
            role=form.role.data,
            status=form.status.data,
            join_date=form.join_date.data
        )

        db.session.add(rec)
        db.session.commit()

        flash("Committee member added.", "success")

        return redirect(url_for('admin.committee_members'))

    return render_template(
        'admin/add_committee_member.html',
        form=form
    )


@admin_bp.route('/committee-members/edit/<int:id>', methods=['GET', 'POST'])
@login_required
def edit_committee_member(id):

    rec = CreditCommitteeMember.query.get_or_404(id)

    form = CommitteeMemberForm(obj=rec)

    if form.validate_on_submit():

        rec.member_no = form.member_no.data
        rec.name = form.name.data
        rec.role = form.role.data
        rec.status = form.status.data
        rec.join_date = form.join_date.data

        db.session.commit()

        flash("Member updated.", "success")

        return redirect(url_for('admin.committee_members'))

    return render_template(
        'admin/add_committee_member.html',
        form=form
    )


@admin_bp.route('/committee-members/deactivate/<int:id>')
@login_required
def deactivate_committee_member(id):

    rec = CreditCommitteeMember.query.get_or_404(id)

    rec.status = "INACTIVE"
    rec.left_date = date.today()

    db.session.commit()

    flash("Member deactivated.", "warning")

    return redirect(url_for('admin.committee_members'))


@admin_bp.route('/committee-members/activate/<int:id>')
@login_required
def activate_committee_member(id):

    rec = CreditCommitteeMember.query.get_or_404(id)

    rec.status = "ACTIVE"
    rec.left_date = None

    db.session.commit()

    flash("Member activated.", "success")

    return redirect(url_for('admin.committee_members'))
    
##  LOAN AND INTEREST PAYMNENT SUMMARY 
from datetime import date, timedelta
from decimal import Decimal

from flask import render_template, abort
from sqlalchemy import text

# Reuse your existing admin_bp and db imports.
# Example:
# from app import db
# from app.admin import admin_bp


# ==========================================================
# SACCO GL ACTIVITY MAPPING
# ==========================================================

GL_ACTIVITIES = {
    "loan_disbursed": {
        "name": "Loan Disbursed",
        "account_no": "M000GL_LOAN",
        "column": "debit_amount",
    },
    "loan_paid": {
        "name": "Loan Paid",
        "account_no": "M000GL_LOAN",
        "column": "credit_amount",
    },
    "member_savings": {
        "name": "Member Savings",
        "account_no": "M000GL_SAVINGS",
        "column": "credit_amount",
    },
    "savings_used_for_loan": {
        "name": "Savings Used to Pay Loan",
        "account_no": "M000GL_SAVINGS",
        "column": "debit_amount",
    },
    "interest_on_loans": {
        "name": "Interest on Loans",
        "account_no": "M000GL_LN_INT",
        "column": "credit_amount",
    },
    "interest_reversed": {
        "name": "Interest on Loan Reversed",
        "account_no": "M000GL_LN_INT",
        "column": "debit_amount",
    },
    "registration_fees": {
        "name": "Registration Fees",
        "account_no": "M000GL_REG_FEE",
        "column": "credit_amount",
    },
    "registration_fees_reversed": {
        "name": "Registration Fees Reversed",
        "account_no": "M000GL_REG_FEE",
        "column": "debit_amount",
    },
}


GL_ACCOUNTS = tuple(sorted({
    activity["account_no"]
    for activity in GL_ACTIVITIES.values()
}))


# ==========================================================
# HELPER: DATE RANGE
# January 1 of current year through today, inclusive.
# ==========================================================

def get_gl_reporting_dates():
    today = date.today()

    start_date = date(today.year - 1, 1, 1)
    end_date = today + timedelta(days=1)

    return start_date, end_date


# ==========================================================
# HELPER: LOAD YEAR-TO-DATE GL TOTALS
# ==========================================================

def get_gl_ytd_totals(start_date, end_date):
    sql = text("""
        SELECT
            account_no,
            COALESCE(SUM(debit_amount), 0) AS total_debit,
            COALESCE(SUM(credit_amount), 0) AS total_credit
        FROM public.transactions
        WHERE account_no IN (
            'M000GL_LOAN',
            'M000GL_SAVINGS',
            'M000GL_LN_INT',
            'M000GL_REG_FEE'
        )
        AND tran_type<>'REVERSAL'
        AND bank_txn_date >= :start_date
        AND bank_txn_date < :end_date
        GROUP BY account_no
    """)

    rows = db.session.execute(
        sql,
        {
            "start_date": start_date,
            "end_date": end_date,
        },
    ).mappings().all()

    totals_by_account = {
        row["account_no"]: row
        for row in rows
    }

    activities = []

    for activity_key, config in GL_ACTIVITIES.items():
        account_no = config["account_no"]
        column = config["column"]

        row = totals_by_account.get(account_no)

        if row is None:
            amount = Decimal("0.00")
        else:
            result_column = ( "total_debit" if column == "debit_amount"    else "total_credit")

            amount = Decimal(str(row[result_column] or 0))

        activities.append({
            "key": activity_key,
            "name": config["name"],
            "account_no": account_no,
            "column": column,
            "amount": amount,
        })

    return activities


# ==========================================================
# ROUTE 1: GL ACCOUNT SUMMARY DASHBOARD
# URL: /gl-account-summary
# ==========================================================

@admin_bp.route("/gl-account-summary", methods=["GET"])
@login_required
def gl_account_summary():
    start_date, end_date = get_gl_reporting_dates()

    activities = get_gl_ytd_totals(
        start_date,
        end_date,
    )

    return render_template(
        "admin/gl_account_summary.html",
        activities=activities,
        start_date=start_date,
        end_date=end_date - timedelta(days=1),
    )


# ==========================================================
# ROUTE 2: MONTHLY ACTIVITY DRILL-DOWN
# URL: /gl-account-summary/<activity_key>
# ==========================================================
@admin_bp.route("/gl-account-summary/<activity_key>", methods=["GET"],)
@login_required
def gl_account_monthly(activity_key):
    config = GL_ACTIVITIES.get(activity_key)

    if config is None:
        abort(404)

    start_date, end_date = get_gl_reporting_dates()

    sql = text("""
        SELECT
            DATE_TRUNC('month', bank_txn_date)::DATE
                AS txn_month,
            COALESCE(SUM(debit_amount), 0)
                AS total_debit,
            COALESCE(SUM(credit_amount), 0)
                AS total_credit,
            COUNT(*) AS transaction_count
        FROM public.transactions
        WHERE account_no = :account_no
        and tran_type <> 'REVERSAL'
          AND bank_txn_date >= :start_date
          AND bank_txn_date < :end_date
        GROUP BY DATE_TRUNC('month', bank_txn_date)
        ORDER BY txn_month
    """)

    rows = db.session.execute(
        sql,
        {
            "account_no": config["account_no"],
            "start_date": start_date,
            "end_date": end_date,
        },
    ).mappings().all()

    monthly_totals = []
    grand_total = Decimal("0.00")

    for row in rows:
        debit = Decimal(str(row["total_debit"] or 0))
        credit = Decimal(str(row["total_credit"] or 0))

        # Select the appropriate transaction direction
        # according to the activity mapping above.
        if config["column"] == "debit_amount":
            activity_amount = debit
        else:
            activity_amount = credit

        grand_total += activity_amount

        monthly_totals.append({
            "txn_month": row["txn_month"],
            "total_debit": debit,
            "total_credit": credit,
            "activity_amount": activity_amount,
            "transaction_count": row["transaction_count"],
        })

    return render_template(
        "admin/gl_account_monthly.html",
        activity_key=activity_key,
        activity_name=config["name"],
        account_no=config["account_no"],
        selected_column=config["column"],
        months=monthly_totals,
        grand_total=grand_total,
        start_date=start_date,
        end_date=end_date - timedelta(days=1),
    )

# SHARE CAPITAL TARGET + RECURRING ALLOCATION
# Append this block to the END of the existing admin.py (the file defining admin_bp).
# Allocation is manual only. Do not add hooks to deposit posting routes.

from functools import wraps
from decimal import Decimal, ROUND_HALF_UP
from datetime import date, datetime
from sqlalchemy import text

SHARE_CAPITAL_GL_SAVINGS = "M000GL_SAVINGS"
SHARE_CAPITAL_GL_CONTROL = "M000GL_SHARE_CAP"
SHARE_CAPITAL_TYPES = ("SHARE_CAPITAL", "EQUITY")  # supports legacy EQUITY accounts


def _share_capital_admin_only(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != "admin":
            flash("You are not authorised to perform share-capital operations.", "danger")
            return redirect(url_for("admin.dashboard"))
        return view(*args, **kwargs)
    return wrapped


def _sc_money(value):
    return Decimal(str(value if value is not None else "0.00")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


def _sc_current_target(lock=False):
    stmt = text("SELECT target_amount FROM share_capital_settings WHERE id=1" + (" FOR UPDATE" if lock else ""))
    value = db.session.execute(stmt).scalar_one_or_none()
    if value is None:
        raise RuntimeError("Share Capital target is not configured. Open Share Capital Settings first.")
    value = _sc_money(value)
    if value <= 0:
        raise RuntimeError("Share Capital target must be greater than zero.")
    return value


def _sc_get_member_pair(member_no, lock=True):
    query = SaccoAccount.query.filter(
        SaccoAccount.member_no == member_no,
        SaccoAccount.status.ilike("active"),
        SaccoAccount.account_type.in_(("SAVINGS",) + SHARE_CAPITAL_TYPES),
    ).order_by(SaccoAccount.account_id)
    if lock:
        query = query.with_for_update()
    accounts = query.all()
    savings = next((a for a in accounts if a.account_type == "SAVINGS"), None)
    share_accounts = [a for a in accounts if a.account_type in SHARE_CAPITAL_TYPES]
    share = next((a for a in share_accounts if a.account_type == "SHARE_CAPITAL"), None)
    if share is None and share_accounts:
        share = share_accounts[0]
    return savings, share


def _sc_all_member_pairs(lock=True):
    member_nos = [r[0] for r in db.session.query(Member.member_no)
                  .filter(Member.member_no != "M000GL")
                  .order_by(Member.member_no).all()]
    pairs = []
    for member_no in member_nos:
        savings, share = _sc_get_member_pair(member_no, lock=lock)
        if savings is not None and share is not None:
            member = Member.query.filter_by(member_no=member_no).first()
            pairs.append((member_no, member.name if member else member_no, savings, share))
    return pairs


def _sc_preview_rows():
    target = _sc_current_target()
    rows = []
    totals = {"eligible": 0, "skipped": 0, "amount": Decimal("0.00"), "savings": Decimal("0.00")}
    for member_no, member_name, savings, share in _sc_all_member_pairs(lock=False):
        savings_balance = _sc_money(savings.balance)
        share_balance = _sc_money(share.balance)
        outstanding = max(Decimal("0.00"), target - share_balance)
        amount = min(max(Decimal("0.00"), savings_balance), outstanding)
        status = "Eligible" if amount > 0 else (
            "Target reached" if outstanding <= 0 else "No available savings"
        )
        if amount > 0:
            totals["eligible"] += 1
            totals["amount"] += amount
            totals["savings"] += savings_balance
        else:
            totals["skipped"] += 1
        rows.append({
            "member_no": member_no, "member_name": member_name,
            "savings_balance": savings_balance, "share_balance": share_balance,
            "target": target, "outstanding": outstanding, "amount": amount,
            "savings_after": savings_balance - amount, "status": status,
        })
    return rows, totals, target


def _sc_add_transaction(member_no, account_no, gl_account, debit, credit,
                         running_balance, narration, reference, tran_type, posted_by, txn_date):
    db.session.add(Transaction(
        txn_no=f"SCA{uuid.uuid4().hex[:20].upper()}",
        member_no=member_no,
        account_no=account_no,
        gl_account=gl_account,
        debit_amount=_sc_money(debit),
        credit_amount=_sc_money(credit),
        running_balance=_sc_money(running_balance),
        reference=reference,
        narration=narration[:100],
        bank_txn_date=txn_date,
        tran_type=tran_type,
        posted_by=(posted_by or "system")[:50],
        created_at=datetime.utcnow(),
    ))


def _sc_next_batch(period, trigger_type, source_reference, target, username):
    # Atomic per-month counter: safely increments for each manual allocation run.
    number = db.session.execute(text("""
        INSERT INTO share_capital_batch_counters(period, last_no)
        VALUES (:period, 1)
        ON CONFLICT (period) DO UPDATE
          SET last_no = share_capital_batch_counters.last_no + 1
        RETURNING last_no
    """), {"period": period}).scalar_one()
    batch_ref = f"SHARECAP-{period.replace('-', '')}-{int(number):04d}"
    batch_id = db.session.execute(text("""
        INSERT INTO share_capital_batches
            (batch_ref, period, status, deduction_per_member, target_amount,
             trigger_type, source_reference, executed_by, created_at)
        VALUES (:ref, :period, 'PROCESSING', 0, :target,
                :trigger, :source, :user, CURRENT_TIMESTAMP)
        RETURNING id
    """), {
        "ref": batch_ref, "period": period, "target": target,
        "trigger": trigger_type, "source": source_reference,
        "user": (username or "system")[:100],
    }).scalar_one()
    return batch_id, batch_ref


def _sc_post_member_allocation(member_no, member_name, savings, share, target,
                               savings_control, share_control, batch_id, batch_ref,
                               username, txn_date):
    savings_before = _sc_money(savings.balance)
    share_before = _sc_money(share.balance)
    outstanding = max(Decimal("0.00"), target - share_before)
    # Entire available savings balance is considered; no fixed KSh 2,000 cap.
    amount = min(max(Decimal("0.00"), savings_before), outstanding)
    if amount <= 0:
        return Decimal("0.00")

    savings.balance = savings_before - amount
    share.balance = share_before + amount
    savings_control.balance = _sc_money(savings_control.balance) - amount
    share_control.balance = _sc_money(share_control.balance) + amount

    # Member subledger: debit savings and credit share capital.
    _sc_add_transaction(member_no, savings.account_number, "SAVINGS", amount, 0,
        savings.balance, "Transfer from savings to share capital", batch_ref,
        "SAVINGS", username, txn_date)
    _sc_add_transaction(member_no, share.account_number, "SHARE_CAPITAL", 0, amount,
        share.balance, "Share capital contribution", batch_ref,
        "SHARE_CAPITAL", username, txn_date)

    # Control subledger: debit savings liability and credit share-capital liability.
    _sc_add_transaction("M000GL", savings_control.account_number, "SAVINGS_CONTROL", amount, 0,
        savings_control.balance, f"Share capital transfer from savings control - {member_no}",
        batch_ref, "LIABILITY", username, txn_date)
    _sc_add_transaction("M000GL", share_control.account_number, "SHARE_CAPITAL_CONTROL", 0, amount,
        share_control.balance, f"Share capital transfer to share capital control - {member_no}",
        batch_ref, "LIABILITY", username, txn_date)

    db.session.execute(text("""
        INSERT INTO share_capital_allocations
            (batch_id, member_no, savings_account_no, share_account_no,
             amount, savings_before, savings_after, share_before, share_after, created_at)
        VALUES (:batch_id, :member_no, :savings_no, :share_no,
                :amount, :savings_before, :savings_after, :share_before, :share_after, CURRENT_TIMESTAMP)
    """), {
        "batch_id": batch_id, "member_no": member_no,
        "savings_no": savings.account_number, "share_no": share.account_number,
        "amount": amount, "savings_before": savings_before,
        "savings_after": savings.balance, "share_before": share_before,
        "share_after": share.balance,
    })
    return amount


def _sc_finish_batch(batch_id, member_count, skipped_count, total_amount):
    db.session.execute(text("""
        UPDATE share_capital_batches
        SET status='COMPLETED', member_count=:members, skipped_count=:skipped,
            total_amount=:amount, completed_at=CURRENT_TIMESTAMP
        WHERE id=:id
    """), {"members": member_count, "skipped": skipped_count,
          "amount": _sc_money(total_amount), "id": batch_id})


@admin_bp.route("/share-capital", methods=["GET"])
@login_required
@_share_capital_admin_only
def share_capital_dashboard():
    rows, totals, target = _sc_preview_rows()
    batches = db.session.execute(text("""
        SELECT id, batch_ref, period, status, trigger_type, member_count,
               skipped_count, total_amount, target_amount, executed_by, created_at
        FROM share_capital_batches ORDER BY id DESC LIMIT 20
    """)).mappings().all()
    setting = db.session.execute(text("""
        SELECT target_amount, effective_date, approval_reference, updated_by, updated_at
        FROM share_capital_settings WHERE id=1
    """)).mappings().first()
    return render_template("admin/share_capital.html", rows=rows, totals=totals,
        batches=batches, target=target, setting=setting, today=date.today().isoformat())


@admin_bp.route("/share-capital/settings", methods=["POST"])
@login_required
@_share_capital_admin_only
def update_share_capital_settings():
    try:
        new_target = _sc_money(request.form.get("target_amount"))
        approval_reference = (request.form.get("approval_reference") or "").strip()
        effective_date = datetime.strptime(request.form.get("effective_date"), "%Y-%m-%d").date()
        if new_target <= 0:
            raise ValueError("Target must be greater than zero.")
        if effective_date > date.today():
            raise ValueError("The effective date cannot be in the future. A future-dated target needs a separate scheduled-approval workflow.")
        if not approval_reference:
            raise ValueError("Enter the Board minute or approval reference.")

        current = db.session.execute(text("""
            SELECT target_amount FROM share_capital_settings WHERE id=1 FOR UPDATE
        """)).scalar_one_or_none()
        if current is None:
            raise RuntimeError("Share Capital settings row is missing. Run the supplied migration first.")
        old_target = _sc_money(current)
        db.session.execute(text("""
            UPDATE share_capital_settings
            SET target_amount=:target, effective_date=:effective,
                approval_reference=:approval, updated_by=:user, updated_at=CURRENT_TIMESTAMP
            WHERE id=1
        """), {"target": new_target, "effective": effective_date,
              "approval": approval_reference, "user": current_user.username})
        # Keep the existing SaccoAccount.limit field aligned for compatibility with other screens.
        share_accounts = SaccoAccount.query.filter(SaccoAccount.account_type.in_(SHARE_CAPITAL_TYPES)).all()
        for account in share_accounts:
            account.limit = new_target
        db.session.execute(text("""
            INSERT INTO share_capital_setting_history
                (old_target, new_target, effective_date, approval_reference, changed_by, changed_at)
            VALUES (:old, :new, :effective, :approval, :user, CURRENT_TIMESTAMP)
        """), {"old": old_target, "new": new_target, "effective": effective_date,
              "approval": approval_reference, "user": current_user.username})
        db.session.commit()
        flash(f"Share Capital target updated from KSh {old_target:,.2f} to KSh {new_target:,.2f}.", "success")
    except Exception as exc:
        db.session.rollback()
        flash(f"Could not update Share Capital target: {exc}", "danger")
    return redirect(url_for("admin.share_capital_dashboard"))


@admin_bp.route("/share-capital/execute", methods=["POST"])
@login_required
@_share_capital_admin_only
def execute_share_capital_allocation():
    try:
        target = _sc_current_target(lock=True)
        txn_date = date.today()
        period = txn_date.strftime("%Y-%m")
        pairs = _sc_all_member_pairs(lock=True)
        savings_control = SaccoAccount.query.filter_by(account_number=SHARE_CAPITAL_GL_SAVINGS).with_for_update().first()
        share_control = SaccoAccount.query.filter_by(account_number=SHARE_CAPITAL_GL_CONTROL).with_for_update().first()
        if savings_control is None or share_control is None:
            raise RuntimeError("Required control accounts M000GL_SAVINGS and M000GL_SHARE_CAP were not found.")

        proposed_total = Decimal("0.00")
        for _member_no, _name, savings, share in pairs:
            proposed_total += min(max(Decimal("0.00"), _sc_money(savings.balance)),
                                  max(Decimal("0.00"), target - _sc_money(share.balance)))
        if _sc_money(savings_control.balance) < proposed_total:
            raise RuntimeError("Savings control balance is below the total proposed transfer. Reconcile before posting.")

        batch_id, batch_ref = _sc_next_batch(period, "MANUAL", None, target, current_user.username)
        posted = skipped = 0
        total = Decimal("0.00")
        for member_no, member_name, savings, share in pairs:
            amount = _sc_post_member_allocation(member_no, member_name, savings, share,
                target, savings_control, share_control, batch_id, batch_ref,
                current_user.username, txn_date)
            if amount > 0:
                posted += 1
                total += amount
            else:
                skipped += 1
        _sc_finish_batch(batch_id, posted, skipped, total)
        db.session.commit()
        flash(f"Share Capital batch {batch_ref} completed: {posted} members allocated, "
              f"{skipped} skipped, total KSh {total:,.2f}.", "success")
    except Exception as exc:
        db.session.rollback()
        current_app.logger.exception("Share Capital manual allocation failed")
        flash(f"Share Capital allocation failed and was rolled back: {exc}", "danger")
    return redirect(url_for("admin.share_capital_dashboard"))


@admin_bp.route("/share-capital/batch/<int:batch_id>", methods=["GET"])
@login_required
@_share_capital_admin_only
def share_capital_batch_detail(batch_id):
    batch = db.session.execute(text("""
        SELECT id, batch_ref, period, status, trigger_type, source_reference,
               target_amount, member_count, skipped_count, total_amount,
               executed_by, created_at, completed_at
        FROM share_capital_batches WHERE id=:id
    """), {"id": batch_id}).mappings().first()
    if not batch:
        flash("Share Capital batch not found.", "warning")
        return redirect(url_for("admin.share_capital_dashboard"))
    allocations = db.session.execute(text("""
        SELECT member_no, savings_account_no, share_account_no, amount,
               savings_before, savings_after, share_before, share_after, created_at
        FROM share_capital_allocations WHERE batch_id=:id ORDER BY member_no
    """), {"id": batch_id}).mappings().all()
    return render_template("admin/share_capital_batch.html", batch=batch, allocations=allocations)


