from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.orm import Mapped, mapped_column, relationship

db = SQLAlchemy()


class Account(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(db.String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(db.String(255))
    role: Mapped[str] = mapped_column(db.ForeignKey("role.code", name="fk_account_role"))


class LoginSession(db.Model):
    token_digest: Mapped[str] = mapped_column(db.String(64), primary_key=True)
    account_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"), index=True)
    expires_at: Mapped[int] = mapped_column(index=True)


class Transmission(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    received_at: Mapped[int] = mapped_column(index=True)
    sender: Mapped[str | None] = mapped_column(db.String(32))
    outcome: Mapped[str] = mapped_column(db.String(40))


class VerifiedObservation(db.Model):
    message_id: Mapped[str] = mapped_column(db.String(36), primary_key=True)
    sender: Mapped[str] = mapped_column(db.String(32), index=True)
    sequence: Mapped[int] = mapped_column(db.BigInteger)
    sent_at: Mapped[int]
    resource: Mapped[dict] = mapped_column(db.JSON)
    __table_args__ = (db.UniqueConstraint("sender", "sequence"),)


class Role(db.Model):
    code: Mapped[str] = mapped_column(db.String(32), primary_key=True)
    label: Mapped[str] = mapped_column(db.String(64), unique=True)


class Ward(db.Model):
    code: Mapped[str] = mapped_column(db.String(32), primary_key=True)
    name: Mapped[str] = mapped_column(db.String(80), unique=True)


class SyntheticPatient(db.Model):
    code: Mapped[str] = mapped_column(db.String(32), primary_key=True)
    ward_code: Mapped[str] = mapped_column(db.ForeignKey("ward.code"), index=True)


class VirtualDevice(db.Model):
    code: Mapped[str] = mapped_column(db.String(32), primary_key=True)
    patient_code: Mapped[str] = mapped_column(db.ForeignKey("synthetic_patient.code"), index=True)


class IntegrityEvent(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    transmission_id: Mapped[int] = mapped_column(db.ForeignKey("transmission.id"), unique=True)
    reason: Mapped[str] = mapped_column(db.String(40))
    recorded_at: Mapped[int]


class Incident(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    integrity_event_id: Mapped[int] = mapped_column(db.ForeignKey("integrity_event.id"), index=True)
    title: Mapped[str] = mapped_column(db.String(160))
    status: Mapped[str] = mapped_column(db.String(32), server_default="open")
    opened_at: Mapped[int]
    closed_at: Mapped[int | None]


class InvestigationStep(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[int] = mapped_column(db.ForeignKey("incident.id"), index=True)
    author_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"))
    summary: Mapped[str] = mapped_column(db.Text)
    evidence_reference: Mapped[str | None] = mapped_column(db.String(255))
    recorded_at: Mapped[int]


class AuditRecord(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(db.ForeignKey("account.id"))
    actor: Mapped[Account | None] = relationship()
    action: Mapped[str] = mapped_column(db.String(64))
    occurred_at: Mapped[int] = mapped_column(index=True)


class TestRun(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    operator_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"))
    scenario: Mapped[str] = mapped_column(db.String(80))
    status: Mapped[str] = mapped_column(db.String(32))
    started_at: Mapped[int]
    finished_at: Mapped[int | None]
