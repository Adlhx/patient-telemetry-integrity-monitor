from time import time
from uuid import uuid4

import pytest
from flask_migrate import upgrade
from werkzeug.security import generate_password_hash

from medguard import create_app
from medguard.models import (
    Account, AuditRecord, CommandReceipt, ControlLease, GeneratedReading, IntegrityEvent,
    LoginSession, QuarantineNote, SimulationRun, VerifiedObservation, Ward, db,
)
from medguard.telemetry import ENDPOINT, signed_headers

PASSWORD = "local phase six test credentials"
KEY = "phase-six-test-telemetry-secret" * 2
DEVICE = "SIM-MON-01"
JUSTIFICATION = "Reset or revoke during the controlled test."


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True, "SECRET_KEY": "phase-six-test-session-secret" * 2, "HMAC_KEY": KEY,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'phase6.sqlite'}",
    })
    with app.app_context():
        upgrade()
        hashed = generate_password_hash(PASSWORD)
        db.session.add_all(Account(username=name, role=role, password_hash=hashed) for name, role in (
            ("admin", "administrator"), ("operator", "lab-operator"), ("reader", "clinical-viewer"),
            ("investigator", "investigator"), ("auditor", "auditor"),
        ))
        db.session.commit()
    return app


def csrf(client):
    with client.session_transaction() as session:
        return session["csrf"]


def login(app, name):
    client = app.test_client()
    client.get("/login")
    assert client.post("/login", data={"csrf": csrf(client), "username": name, "password": PASSWORD}).status_code == 302
    return client


def control(client, tab, action, **fields):
    return client.post(f"/monitors/{DEVICE}/control", data={
        "csrf": csrf(client), "tab": tab, "action": action,
        "command_id": str(uuid4()), **fields,
    })


def pulse(client, tab):
    return client.post(f"/monitors/{DEVICE}/heartbeat", data={"csrf": csrf(client), "tab": tab})


def test_access_dashboard_reports_only_current_tabs_and_revokes_with_justification(app):
    admin, operator, reader, auditor = [login(app, name) for name in ("admin", "operator", "reader", "auditor")]
    operator.get(f"/monitors/{DEVICE}")
    reader.get(f"/monitors/{DEVICE}")
    tab = str(uuid4())
    assert pulse(reader, str(uuid4())).status_code == 200
    assert pulse(operator, tab).status_code == 200
    assert control(operator, tab, "acquire").status_code == 200
    with app.app_context():
        operator_session = db.session.scalar(db.select(LoginSession).join(Account).where(Account.username == "operator"))
        reader_session = db.session.scalar(db.select(LoginSession).join(Account).where(Account.username == "reader"))
        assert operator_session.started_at and operator_session.last_activity_at >= operator_session.started_at
        operator_id, reader_id = operator_session.public_id, reader_session.public_id
        reader_session.expires_at = int(time()) - 1
        db.session.commit()
    assert reader.get("/user-access").status_code == 302  # Expiry applies to a still-present browser cookie.
    page = admin.get("/user-access").text
    assert "Lab Operator" in page and "Clinical Viewer" in page and "Expired" in page
    assert f"/user-access/{operator_id}/revoke" in page
    assert f"/user-access/{reader_id}/revoke" not in page
    assert '<td>SIM-MON-01</td><td>SIM-MON-01</td>' in page
    assert "No matching sessions" not in admin.get("/user-access?state=expired").text
    assert "Revoke session" not in auditor.get("/user-access").text
    endpoint = f"/user-access/{operator_id}/revoke"
    assert auditor.post(endpoint, data={"csrf": csrf(auditor), "confirm": "yes", "justification": JUSTIFICATION}).status_code == 403
    denied = admin.post(endpoint, data={"csrf": csrf(admin), "confirm": "yes"}, follow_redirects=True)
    assert "Enter a justification" in denied.text
    assert pulse(operator, tab).status_code == 200
    assert admin.post(endpoint, data={"csrf": csrf(admin), "confirm": "yes", "justification": JUSTIFICATION}).status_code == 303
    assert pulse(operator, tab).status_code == 302
    with app.app_context():
        assert db.session.get(ControlLease, DEVICE) is None
        result = db.session.scalar(db.select(AuditRecord).filter_by(action="auth.session_revoked"))
        assert result.actor.username == "admin"
        assert result.details["affected_user"] == "operator"
        assert result.details["justification"] == JUSTIFICATION
    assert "auth · access denied" in admin.get("/access-history?category=denied").text
    assert "auth · session revoked" in admin.get("/access-history?category=authentication").text


def test_duplicate_monitor_and_lab_commands_have_one_effect(app):
    admin, operator, reader = [login(app, name) for name in ("admin", "operator", "reader")]
    for client in (admin, operator, reader):
        client.get(f"/monitors/{DEVICE}")
    tab = str(uuid4())
    assert control(admin, tab, "acquire").status_code == 200
    assert control(operator, str(uuid4()), "acquire").status_code == 409
    assert control(reader, str(uuid4()), "start").status_code == 403
    assert "Send once" not in reader.get(f"/monitors/{DEVICE}").text
    assert control(admin, tab, "reset").status_code == 400
    assert control(admin, tab, "revoke", confirm="yes").status_code == 400
    key = str(uuid4())
    assert control(admin, tab, "send", command_id=key).status_code == 200
    duplicate = control(admin, tab, "send", command_id=key)
    assert duplicate.status_code == 200 and duplicate.json["duplicate"]
    assert control(admin, tab, "start", command_id=key).status_code == 409
    data = {"csrf": csrf(admin), "monitor": DEVICE, "protocol": "FHIR", "scenario": "drop",
            "confirm": "yes", "command_id": str(uuid4())}
    first, second = (admin.post("/tamper-lab", data=data) for _ in range(2))
    assert first.status_code == second.status_code == 303 and first.location == second.location
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(GeneratedReading)) == 1
        assert db.session.scalar(db.select(db.func.count()).select_from(VerifiedObservation)) == 1
        assert db.session.scalar(db.select(db.func.count()).select_from(SimulationRun)) == 1
        assert db.session.scalar(db.select(db.func.count()).select_from(CommandReceipt)) == 3
    history = admin.get("/access-history?category=simulation").text
    assert "lab · simulation completed" in history and "send verified" in history
    assert "control conflict" in admin.get("/access-history?category=denied").text


def test_quarantine_annotations_cannot_promote_observations(app):
    reviewer, auditor, reader = [login(app, name) for name in ("investigator", "auditor", "reader")]
    headers, observation = signed_headers(KEY, DEVICE, 73)
    legitimate = reviewer.post(ENDPOINT, json=observation, headers=headers)
    assert legitimate.status_code == 201
    headers, observation = signed_headers("wrong lab signing key fixture", DEVICE, 99)
    rejected_id = headers["X-MedGuard-ID"]
    assert reviewer.post(ENDPOINT, json=observation, headers=headers).status_code == 401
    assert reader.get("/quarantine").status_code == 403
    page = reader.get("/").text
    assert 'class="vital">73<' in page and 'class="vital">99<' not in page
    assert "Rejected transmission with an unverified sender claim" in page
    assert "Last verified" in page and "ago" in page
    monitor = reader.get(f"/monitors/{DEVICE}").text
    assert "Last verified" in monitor and "ago" in monitor
    listing = reviewer.get("/quarantine?protocol=FHIR&reason=signature").text
    assert rejected_id in listing and "HMAC mismatch" in listing
    with app.app_context():
        entry = db.session.scalar(db.select(IntegrityEvent))
        path = f"/quarantine/{entry.id}"
        assert entry.transmission.sender is None
        assert entry.transmission.claimed_sender == DEVICE
    inspection = reviewer.get(path).text
    assert "Unverified sender claim" in inspection and "Save annotation" in inspection
    assert "Save annotation" not in auditor.get(path).text
    assert auditor.post(path + "/notes", data={"csrf": csrf(auditor), "note": JUSTIFICATION}).status_code == 403
    assert reviewer.post(path + "/notes", data={"csrf": csrf(reviewer), "note": JUSTIFICATION}).status_code == 303
    assert JUSTIFICATION in reviewer.get(path).text
    assert reviewer.post(path + "/accept", data={"csrf": csrf(reviewer)}).status_code == 404
    assert reviewer.get(f"{ENDPOINT}/{rejected_id}").status_code == 404
    assert reviewer.get(legitimate.location).json["valueQuantity"]["value"] == 73
    recovered_headers, recovered = signed_headers(KEY, DEVICE, 75)
    assert reviewer.post(ENDPOINT, json=recovered, headers=recovered_headers).status_code == 201
    assert "Rejected transmission with an unverified sender claim" not in reader.get("/").text
    with app.app_context():
        assert db.session.get(VerifiedObservation, rejected_id) is None
        assert db.session.scalar(db.select(QuarantineNote)).actor.username == "investigator"
        assert db.session.scalar(db.select(db.func.count()).select_from(IntegrityEvent)) == 1


def test_inventory_remove_requires_confirmation_and_justification(app):
    admin, reader = [login(app, name) for name in ("admin", "reader")]
    path = "/inventory/ward/SIM-WARD-TEST"
    admin.get("/hospital")
    fields = {"csrf": csrf(admin), "action": "save", "name": "Temporary lab ward", "code": "SIM-WARD-TEST"}
    assert admin.post("/inventory/ward/new", data=fields).status_code == 303
    assert reader.get(path).status_code == 403
    fields = {"csrf": csrf(admin), "action": "delete"}
    missing_confirmation = admin.post(path, data={**fields, "justification": JUSTIFICATION}, follow_redirects=True)
    assert "Confirm the removal" in missing_confirmation.text
    missing_justification = admin.post(path, data={**fields, "confirm": "yes"}, follow_redirects=True)
    assert "Enter a justification" in missing_justification.text
    assert admin.post(path, data={**fields, "confirm": "yes", "justification": JUSTIFICATION}).status_code == 303
    with app.app_context():
        assert db.session.get(Ward, "SIM-WARD-TEST") is None
    assert JUSTIFICATION in admin.get("/access-history?category=configuration").text
