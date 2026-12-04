import csv
import io
import re

import pytest
from flask_migrate import upgrade
from sqlalchemy import delete, update
from werkzeug.security import generate_password_hash

from medguard import create_app
from medguard.audit_chain import verify_chain
from medguard.experiments import experiment_attempts, metrics
from medguard.fixture_gateway import SCENARIOS
from medguard.models import Account, AuditRecord, Experiment, SecurityEvent, SimulationRun, Transmission, VerifiedObservation, db

PASSWORD = "phase seven synthetic password"


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True, "SECRET_KEY": "phase-seven-session-fixture" * 2,
        "HMAC_KEY": "phase-seven-signing-fixture" * 2,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'experiment.sqlite'}",
    })
    with app.app_context():
        upgrade()
        hashed = generate_password_hash(PASSWORD)
        db.session.add_all([
            Account(username="admin", role="administrator", password_hash=hashed),
            Account(username="observer", role="auditor", password_hash=hashed),
            Account(username="operator", role="lab-operator", password_hash=hashed),
        ])
        db.session.commit()
    return app


def login(app, username="admin"):
    client = app.test_client()
    form = client.get("/login").text
    csrf = re.search(r'name="csrf" value="([^"]+)"', form)[1]
    assert client.post("/login", data={"username": username, "password": PASSWORD, "csrf": csrf}).status_code == 302
    return client


def run(client, iterations=2, scenarios=None):
    page = client.get("/experiments").text
    form = {field: re.search(fr'name="{field}" value="([^"]+)"', page)[1]
            for field in ("csrf", "command_id")}
    form.update(device="SIM-MON-01", iterations=iterations, seed=808, protocol=["HL7", "FHIR"],
                scenario=list(SCENARIOS) if scenarios is None else scenarios)
    response = client.post("/experiments", data=form)
    assert response.status_code == 303
    return response.location, form


def test_all_fixed_scenarios_measured_over_real_loopback_transports(app):
    client = login(app)
    address, form = run(client)
    assert client.post("/experiments", data=form).location == address
    assert client.get(address).status_code == 200
    with app.app_context():
        experiment = db.session.scalar(db.select(Experiment))
        assert experiment.status == "completed" and experiment.finished_at
        attempts = experiment_attempts(experiment.id)
        totals = metrics(attempts)
        assert totals == {
            "attempts": 56, "transmissions": 52, "accepted_legitimate": 12, "detected": 28, "missed": 0,
            "false_rejections": 0, "replay_detections": 8, "dropped": 4, "transport_failures": 0,
            "detection_rate": 100.0, "false_rejection_rate": 0.0,
            "verification_ms": totals["verification_ms"], "round_trip_ms": totals["round_trip_ms"],
        }
        assert totals["round_trip_ms"] > totals["verification_ms"] > 0
        assert db.session.scalar(db.select(db.func.count()).select_from(VerifiedObservation)) == 12
        assert db.session.scalar(db.select(db.func.count()).select_from(SecurityEvent)) == 40
        assert db.session.scalar(db.select(db.func.count()).select_from(SimulationRun)) == 48
        deliveries = db.session.scalars(db.select(Transmission)).all()
        assert len(deliveries) == 52
        assert all(entry.source.startswith("127.0.0.1") and entry.fixture_attempt for entry in deliveries)
        for (_, left), (_, right) in zip(
            [row for row in attempts if row[0].protocol == "HL7"],
            [row for row in attempts if row[0].protocol == "FHIR"], strict=True,
        ):
            assert left["original"]["values"] == right["original"]["values"]
        assert all(result["end_to_end_us"] is None for _, result in attempts if result["transport"] == "dropped")
        assert all(result["simulated_age"] == 121 for run, result in attempts if run.scenario == "delay")
    analytics = client.get("/analytics").text
    assert "Protocol comparison" in analytics and "Mean receiver processing" in analytics
    response = client.get("/reports/experiments.csv?experiment=1")
    records = list(csv.DictReader(io.StringIO(response.text)))
    assert len(records) == 56
    assert any(record["Observed"] == "replay" for record in records)
    assert b"%PDF-" in client.get("/reports/experiments.pdf?experiment=1").data[:6]


def test_audit_chain_reports_edit_and_tail_deletion(app):
    client = login(app)
    other = login(app, "observer")
    assert "Verified" in other.get("/audit/continuity").text
    with app.app_context():
        rows = db.session.scalars(db.select(AuditRecord).order_by(AuditRecord.chain_index)).all()
        assert verify_chain()["checked"] == 2
        entry_id = rows[0].id
        db.session.execute(update(AuditRecord).where(AuditRecord.id == entry_id).values(action="edited"))
        db.session.commit()
        assert not verify_chain()["valid"]
        db.session.execute(update(AuditRecord).where(AuditRecord.id == entry_id).values(action="auth.login"))
        db.session.commit()
        assert verify_chain()["valid"]
        db.session.execute(delete(AuditRecord).where(AuditRecord.chain_index == 2))
        db.session.commit()
        assert verify_chain()["first_error"] == "Recorded audit head"
    assert "Continuity check failed" in client.get("/audit/continuity").text


def test_reports_apply_existing_role_boundaries_and_generate_both_formats(app):
    auditor, operator = login(app, "observer"), login(app, "operator")
    for dataset in ("experiments", "transmissions", "incidents", "cases", "access", "verification", "audit"):
        csv_export, pdf_export = (auditor.get(f"/reports/{dataset}.{fmt}") for fmt in ("csv", "pdf"))
        assert csv_export.status_code == 200 and csv_export.mimetype == "text/csv"
        assert pdf_export.status_code == 200 and pdf_export.data.startswith(b"%PDF-")
        assert "attachment" in pdf_export.headers["Content-Disposition"]
    assert operator.get("/reports/access.pdf").status_code == 403
    assert operator.get("/reports/experiments.csv").status_code == 200
    assert auditor.post("/experiments", data={}).status_code == 403


def test_transport_failure_is_recorded_without_an_integrity_decision(app, monkeypatch):
    from medguard import experiments

    def disconnected(_port, _signal):
        raise ConnectionRefusedError("Synthetic transport failure")

    monkeypatch.setattr(experiments, "fhir_round_trip", disconnected)
    client = login(app)
    page = client.get("/experiments").text
    form = {field: re.search(fr'name="{field}" value="([^"]+)"', page)[1]
            for field in ("csrf", "command_id")}
    form.update(device="SIM-MON-01", iterations=2, seed=1, protocol="FHIR", scenario="normal")
    assert client.post("/experiments", data=form).status_code == 303
    with app.app_context():
        experiment = db.session.scalar(db.select(Experiment))
        assert experiment.status == "interrupted"
        [(run, result)] = experiment_attempts()
        assert run.experiment_id == experiment.id
        assert result["transport"] == "failed" and result["outcome"] == "transport_failure"
        measured = metrics([(run, result)])
        assert measured["transmissions"] == measured["transport_failures"] == 1
        assert measured["false_rejections"] == measured["detected"] == 0
        assert measured["false_rejection_rate"] is None
        assert db.session.scalar(db.select(SecurityEvent)) is None
