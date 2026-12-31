from flask_wtf import FlaskForm
from wtforms import SubmitField, TextAreaField, SelectField, BooleanField
from wtforms.validators import DataRequired


class BalanceSMSForm(FlaskForm):

    template = SelectField(
    "SMS Type",
    choices=[
        ("SAVINGS", "Savings Balance"),
        ("LOAN", "Loan Balance")
    ]
    )

    message = TextAreaField(
        "Message",
        validators=[DataRequired()],
        render_kw={"rows": 12}
    )

    active_only = BooleanField(
        "Send to Active Members Only",
        default=True
    )

    submit = SubmitField("Send SMS")