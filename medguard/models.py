from datetime import date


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
    public_id: Mapped[str | None] = mapped_column(db.String(36))
    account: Mapped[Account] = relationship()
    __table_args__ = (db.UniqueConstraint("public_id", name="uq_login_session_public_id"),)
    started_at: Mapped[int | None]
    last_activity_at: Mapped[int | None]


class Transmission(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    received_at: Mapped[int] = mapped_column(index=True)
    sender: Mapped[str | None] = mapped_column(db.String(32))
    claimed_sender: Mapped[str | None] = mapped_column(db.String(32), index=True)
    outcome: Mapped[str] = mapped_column(db.String(40))
    protocol: Mapped[str] = mapped_column(db.String(12), server_default="FHIR")
    message_id: Mapped[str | None] = mapped_column(db.String(36))
    sent_at: Mapped[int | None]
    source: Mapped[str | None] = mapped_column(db.String(120))
    destination: Mapped[str | None] = mapped_column(db.String(160))
    processing_us: Mapped[int | None]
    request_summary: Mapped[str | None] = mapped_column(db.String(80))
    response_summary: Mapped[str | None] = mapped_column(db.String(80))
    simulation_id: Mapped[int | None] = mapped_column(db.ForeignKey("simulation_run.id", name="fk_transmission_simulation"), index=True)
    fixture_attempt: Mapped[int | None]
    source_row_id: Mapped[int | None] = mapped_column(db.ForeignKey("dataset_observation.id", name="fk_transmission_source_row"))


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
    interval_seconds: Mapped[int] = mapped_column(server_default="5")
    seed: Mapped[int] = mapped_column(server_default="1")
    state: Mapped[str] = mapped_column(db.String(12), server_default="stopped")
    sample_index: Mapped[int] = mapped_column(server_default="0")
    run: Mapped[int] = mapped_column(server_default="0")
    next_sample_at: Mapped[int | None]
    archived: Mapped[bool] = mapped_column(server_default=db.false())


class IntegrityEvent(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    transmission_id: Mapped[int] = mapped_column(db.ForeignKey("transmission.id"), unique=True)
    transmission: Mapped[Transmission] = relationship()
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
    details: Mapped[dict | None] = mapped_column(db.JSON)
    occurred_at: Mapped[int] = mapped_column(index=True)

    chain_index: Mapped[int | None] = mapped_column(db.BigInteger)
    __table_args__ = (db.UniqueConstraint("chain_index", name="uq_audit_chain_index"),)
    previous_hash: Mapped[str | None] = mapped_column(db.String(64))
    entry_hash: Mapped[str | None] = mapped_column(db.String(64))


class AuditHead(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(db.BigInteger)
    digest: Mapped[str] = mapped_column(db.String(64))


class TestRun(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    operator_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"))
    scenario: Mapped[str] = mapped_column(db.String(80))
    status: Mapped[str] = mapped_column(db.String(32))
    started_at: Mapped[int]
    finished_at: Mapped[int | None]


class GeneratedReading(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    device_code: Mapped[str] = mapped_column(db.ForeignKey("virtual_device.code"), index=True)
    patient_code: Mapped[str] = mapped_column(db.String(32))
    run: Mapped[int]
    sample_index: Mapped[int]
    generated_at: Mapped[int]
    source_row_id: Mapped[int | None] = mapped_column(db.ForeignKey("dataset_observation.id", name="fk_reading_source_row"))
    values: Mapped[dict] = mapped_column(db.JSON)
    __table_args__ = (db.UniqueConstraint("device_code", "run", "sample_index"),)


class MonitorView(db.Model):
    device_code: Mapped[str] = mapped_column(db.ForeignKey("virtual_device.code"), primary_key=True)
    login_digest: Mapped[str] = mapped_column(db.String(64), primary_key=True)
    tab_id: Mapped[str] = mapped_column(db.String(36), primary_key=True)
    account_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"))
    expires_at: Mapped[int] = mapped_column(index=True)


class ControlLease(db.Model):
    device_code: Mapped[str] = mapped_column(db.ForeignKey("virtual_device.code"), primary_key=True)
    login_digest: Mapped[str] = mapped_column(db.String(64))
    tab_id: Mapped[str] = mapped_column(db.String(36))
    account_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"))
    expires_at: Mapped[int] = mapped_column(index=True)


class MonitorAccessEvent(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    device_code: Mapped[str] = mapped_column(db.String(32), index=True)
    ward_code: Mapped[str] = mapped_column(db.String(32), index=True)
    account_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"), index=True)
    account: Mapped[Account] = relationship()
    kind: Mapped[str] = mapped_column(db.String(12))
    action: Mapped[str] = mapped_column(db.String(40))
    details: Mapped[dict | None] = mapped_column(db.JSON)
    occurred_at: Mapped[int] = mapped_column(index=True)


class SimulationRun(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    operator_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"))
    device_code: Mapped[str] = mapped_column(db.ForeignKey("virtual_device.code"), index=True)
    protocol: Mapped[str] = mapped_column(db.String(12))
    scenario: Mapped[str] = mapped_column(db.String(32))
    created_at: Mapped[int] = mapped_column(index=True)
    attempts: Mapped[list] = mapped_column(db.JSON)

    experiment_id: Mapped[int | None] = mapped_column(db.ForeignKey("experiment.id", name="fk_simulation_experiment"), index=True)
    iteration: Mapped[int | None]


class Experiment(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    operator_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"))
    operator: Mapped[Account] = relationship()
    device_code: Mapped[str] = mapped_column(db.ForeignKey("virtual_device.code"))
    seed: Mapped[int]
    iterations: Mapped[int]
    protocols: Mapped[list] = mapped_column(db.JSON)
    scenarios: Mapped[list] = mapped_column(db.JSON)
    configuration: Mapped[dict] = mapped_column(db.JSON)
    status: Mapped[str] = mapped_column(db.String(20))
    started_at: Mapped[int]
    finished_at: Mapped[int | None]


class ServicePulse(db.Model):
    name: Mapped[str] = mapped_column(db.String(32), primary_key=True)
    observed_at: Mapped[int]


class SecurityEvent(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    classification: Mapped[str] = mapped_column(db.String(40), index=True)
    detected_at: Mapped[int] = mapped_column(index=True)
    protocol: Mapped[str] = mapped_column(db.String(12), index=True)
    device_code: Mapped[str | None] = mapped_column(db.String(32), index=True)
    source: Mapped[str | None] = mapped_column(db.String(120))
    transmission_id: Mapped[int | None] = mapped_column(db.ForeignKey("transmission.id"), unique=True)
    audit_id: Mapped[int | None] = mapped_column(db.ForeignKey("audit_record.id"), unique=True)
    transmission: Mapped[Transmission | None] = relationship()


class InvestigationCase(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(db.String(40), unique=True)
    title: Mapped[str] = mapped_column(db.String(160))
    description: Mapped[str] = mapped_column(db.Text)
    detected_at: Mapped[int] = mapped_column(index=True)
    created_at: Mapped[int]
    investigator_id: Mapped[int | None] = mapped_column(db.ForeignKey("account.id"), index=True)
    investigator: Mapped[Account | None] = relationship(foreign_keys=[investigator_id])
    status: Mapped[str] = mapped_column(db.String(24), index=True)
    due_date: Mapped["date | None"] = mapped_column(db.Date)
    independent_review: Mapped[bool]
    comparison: Mapped[str | None] = mapped_column(db.Text)
    comparison_kind: Mapped[str | None] = mapped_column(db.String(24))
    findings: Mapped[str | None] = mapped_column(db.Text)
    cause: Mapped[str | None] = mapped_column(db.Text)
    recommendation: Mapped[str | None] = mapped_column(db.Text)
    resolution: Mapped[str | None] = mapped_column(db.Text)
    submitted_by: Mapped[int | None] = mapped_column(db.ForeignKey("account.id"))
    reviewer_id: Mapped[int | None] = mapped_column(db.ForeignKey("account.id"))
    reviewer: Mapped[Account | None] = relationship(foreign_keys=[reviewer_id])
    reviewed_at: Mapped[int | None]
    review_notes: Mapped[str | None] = mapped_column(db.Text)
    closed_by: Mapped[int | None] = mapped_column(db.ForeignKey("account.id"))
    closer: Mapped[Account | None] = relationship(foreign_keys=[closed_by])
    closed_at: Mapped[int | None]
    closure_notes: Mapped[str | None] = mapped_column(db.Text)


class CaseEvent(db.Model):
    case_id: Mapped[int] = mapped_column(db.ForeignKey("investigation_case.id"), primary_key=True)
    event_id: Mapped[int] = mapped_column(db.ForeignKey("security_event.id"), primary_key=True)
    event: Mapped[SecurityEvent] = relationship()


class CaseEvidence(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(db.ForeignKey("investigation_case.id"), index=True)
    actor_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"))
    actor: Mapped[Account] = relationship()
    event_id: Mapped[int | None] = mapped_column(db.ForeignKey("security_event.id"))
    kind: Mapped[str] = mapped_column(db.String(24))
    label: Mapped[str] = mapped_column(db.String(160))
    content: Mapped[str] = mapped_column(db.Text)
    sha256: Mapped[str] = mapped_column(db.String(64))
    recorded_at: Mapped[int]


class CaseActivity(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(db.ForeignKey("investigation_case.id"), index=True)
    actor_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"))
    actor: Mapped[Account] = relationship()
    action: Mapped[str] = mapped_column(db.String(40))
    text: Mapped[str] = mapped_column(db.Text)
    occurred_at: Mapped[int]


class CommandReceipt(db.Model):
    login_digest: Mapped[str] = mapped_column(
        db.ForeignKey("login_session.token_digest", ondelete="CASCADE"), primary_key=True,
    )
    command_id: Mapped[str] = mapped_column(db.String(36), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(db.String(64))
    result_id: Mapped[int | None]


class QuarantineNote(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(db.ForeignKey("integrity_event.id"), index=True)
    actor_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"))
    actor: Mapped[Account] = relationship()
    text: Mapped[str] = mapped_column(db.Text)
    recorded_at: Mapped[int]


class SecondaryDataset(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(db.String(64))
    checksum: Mapped[str] = mapped_column(db.String(64), unique=True)
    size: Mapped[int]
    raw: Mapped[bytes] = mapped_column(db.LargeBinary)
    uploaded_at: Mapped[int]
    uploader_id: Mapped[int] = mapped_column(db.ForeignKey("account.id"))
    row_count: Mapped[int]
    valid_count: Mapped[int]
    invalid_count: Mapped[int]
    archived_at: Mapped[int | None]


class DatasetObservation(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    dataset_id: Mapped[int] = mapped_column(db.ForeignKey("secondary_dataset.id"))
    row_number: Mapped[int]
    offset: Mapped[float]
    values: Mapped[dict] = mapped_column(db.JSON)
    __table_args__ = (db.UniqueConstraint("dataset_id", "row_number"),)


class DatasetReplay(db.Model):
    device_code: Mapped[str] = mapped_column(db.ForeignKey("virtual_device.code"), primary_key=True)
    dataset_id: Mapped[int] = mapped_column(db.ForeignKey("secondary_dataset.id"))
    dataset: Mapped[SecondaryDataset] = relationship()
    speed: Mapped[float]
    loop: Mapped[bool]
    protocol: Mapped[str] = mapped_column(db.String(4))
    first_row: Mapped[int]
    current_row: Mapped[int | None]
    due_at: Mapped[float | None]
    replayed: Mapped[int] = mapped_column(default=0)
