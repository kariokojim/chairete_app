# sacco_app/models/sms.py

from sacco_app.extensions import db
from datetime import datetime


class SMSTemplate(db.Model):
    __tablename__ = "sms_templates"

    id = db.Column(db.Integer, primary_key=True)

    template_name = db.Column(db.String(100), unique=True, nullable=False)

    message = db.Column(db.Text, nullable=False)

    active = db.Column(db.Boolean, default=True)

    created_by = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    



class SMSBatch(db.Model):
    __tablename__ = "sms_batches"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    batch_no = db.Column(
        db.String(30),
        unique=True,
        nullable=False
    )

    sms_type = db.Column(
        db.String(20),
        nullable=False
    )

    total_recipients = db.Column(
        db.Integer,
        default=0
    )

    sent_count = db.Column(
        db.Integer,
        default=0
    )

    failed_count = db.Column(
        db.Integer,
        default=0
    )

    status = db.Column(
        db.String(30),
        default="PENDING"
    )

    created_by = db.Column(
        db.String(50),
        nullable=False
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )

    completed_at = db.Column(
        db.DateTime
    )

    messages = db.relationship(
        "SMSHistory",
        back_populates="batch",
        cascade="all, delete-orphan"
    )

    def __repr__(self):
        return f"<SMSBatch {self.batch_no}>"


class SMSHistory(db.Model):
    __tablename__ = "sms_history"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    batch_id = db.Column(
        db.Integer,
        db.ForeignKey("sms_batches.id"),
        nullable=False
    )

    member_no = db.Column(
        db.String(20),
        nullable=False
    )

    phone = db.Column(
        db.String(20),
        nullable=False
    )

    message = db.Column(
        db.Text,
        nullable=False
    )

    sms_type = db.Column(
        db.String(20),
        nullable=False
    )

    status = db.Column(
        db.String(20),
        default="PENDING"
    )

    provider_response = db.Column(
        db.Text
    )

    provider_reference = db.Column(
        db.String(100)
    )

    retry_count = db.Column(
        db.Integer,
        default=0
    )

    sent_at = db.Column(
        db.DateTime
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )

    batch = db.relationship(
        "SMSBatch",
        back_populates="messages"
    )

    def __repr__(self):
        return f"<SMSHistory {self.member_no} {self.status}>"