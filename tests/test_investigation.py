from uuid import uuid4
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO

import pytest
from flask_migrate import upgrade
from sqlalchemy import text
from werkzeug.security import generate_password_hash

from medguard import create_app
from medguard.models import (
    Account, AuditRecord, CaseActivity, CaseEvidence, InvestigationCase, SecurityEvent, Transmission, db,
)
from medguard.telemetry import ENDPOINT, signed_headers

PASSWORD = "simulation investigation passphrase"
FINDINGS = {
    "findings": "The receiver rejected the submitted synthetic observation.",
    "cause": "The selected fixture was modified after its authentication tag was created.",
    "recommendation": "Preserve the original fixture and verify the sender boundary before retrying.",
    "resolution": "The lab workflow retained the last accepted observation and preserved evidence.",
}


def make_app(tmp_path):
    return create_app({
        "TESTING": True, "SECRET_KEY": "investigation-session-test" * 2,
        "HMAC_KEY": "investigation-telemetry-test" * 2,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'investigation.sqlite'}",
    })


@pytest.fixture
def app(tmp_path):
    app = make_app(tmp_path)
    with app.app_context():
        upgrade()
        hashed = generate_password_hash(PASSWORD)
        db.session.add_all(Account(username=name, role=role, password_hash=hashed) for name, role in (
            ("admin", "administrator"), ("investigator", "investigator"),
            ("reviewer", "security-analyst"), ("auditor", "auditor"), ("viewer", "clinical-viewer"),
        ))
        db.session.commit()
    return app


def csrf(client):
    with client.session_transaction() as session:
        return session["csrf"]


def login(app, name, password=PASSWORD):
    client = app.test_client()
    assert client.get("/login").status_code == 200
    response = client.post("/login", data={"username": name, "password": password, "csrf": csrf(client)})
    assert response.status_code == (302 if password == PASSWORD else 401)
    return client


def account_id(app, name):
    with app.app_context():
        return db.session.scalar(db.select(Account.id).filter_by(username=name))


def fixture(client, protocol, scenario):
    client.get("/tamper-lab")
    assert client.post("/tamper-lab", data={
        "csrf": csrf(client), "monitor": "SIM-MON-04", "protocol": protocol, "scenario": scenario, "command_id": str(uuid4()), "confirm": "yes",
    }).status_code == 303


def open_case(client, event_ids, assignee, mode="independent"):
    page = client.get("/security-events")
    assert page.status_code == 200
    url = "/investigations/new?" + "&".join(f"event_id={event}" for event in event_ids)
    assert client.get(url).status_code == 200
    response = client.post("/investigations/new", data={
        "csrf": csrf(client), "event_id": [str(event) for event in event_ids], "title": "Synthetic telemetry review",
        "description": "Review the linked synthetic observations and preserve the protocol evidence.",
        "investigator": str(assignee), "due_date": "2099-03-10", "review": mode,
    })
    assert response.status_code == 303
    return response.location


def perform(client, address, action, **payload):
    assert client.get(address).status_code == 200
    result = client.post(address + "/actions", data={"csrf": csrf(client), "action": action, **payload},
                         follow_redirects=True)
    assert result.status_code == 200
    return result.text


def stage(page, percent):
    assert f'value="{percent}" max="100"' in page


def test_case_from_two_tamper_events_to_independent_closure_and_reopen(app):
    admin, investigator, reviewer, auditor = [login(app, name) for name in ("admin", "investigator", "reviewer", "auditor")]
    fixture(admin, "FHIR", "heart-rate")
    fixture(admin, "HL7", "spo2")
    with app.app_context():
        events = db.session.scalars(db.select(SecurityEvent).order_by(SecurityEvent.id)).all()
        event_ids = [event.id for event in events]
        detected = datetime.fromtimestamp(events[0].detected_at, UTC).date().isoformat()
        assert [event.protocol for event in events] == ["FHIR", "HL7"]
        assert all(event.classification == "signature" and event.device_code == "SIM-MON-04" for event in events)
        assert all(event.transmission.sender is None for event in events)

    url = open_case(investigator, event_ids, account_id(app, "admin"))
    detail = investigator.get(url).text
    stage(detail, 20)
    assert "Trusted lab fixture" in detail and "Recorded lab operator: admin" in detail
    assert "Actor attribution requires supporting evidence." in detail
    assert auditor.get(url).status_code == 200
    assert auditor.post(url + "/actions", data={"csrf": csrf(auditor), "action": "triage"}).status_code == 403
    assert login(app, "viewer").get(url).status_code == 403
    assert "unavailable in the current workflow" in perform(investigator, url, "close", note="Attempt to close early.")
    assert "Mark triaged" not in perform(investigator, url, "triage")
    assert "2099-03-11" in perform(investigator, url, "assign", investigator=account_id(app, "investigator"),
                                   due_date="2099-03-11")
    perform(investigator, url, "start")
    compare = "Both originals are retained synthetic fixtures. The received values differ after signing."
    assert "before comparing" in perform(investigator, url, "compare", comparison=compare)
    for event in event_ids:
        stage(perform(investigator, url, "evidence", kind="snapshot", event_id=event), 40)
    stage(perform(investigator, url, "compare", comparison=compare), 60)
    assert "Add comment" in perform(investigator, url, "comment", note="Second monitor check completed.")
    stage(perform(investigator, url, "findings", **FINDINGS), 80)
    stage(perform(investigator, url, "submit"), 80)
    denied = perform(investigator, url, "approve", note="Attempting to approve my submitted findings.")
    assert "requires review by a different investigator" in denied
    assert "Awaiting Review" in denied
    stage(perform(reviewer, url, "approve", note="Verified the evidence hashes and corrective action."), 100)
    assert "Closure notes must contain" in perform(reviewer, url, "close", note="ok")
    closed = perform(reviewer, url, "close", note="Approved evidence and documented resolution are retained.")
    assert "Closed" in closed and "Review and approval" in closed
    filters = f"/investigations?status=closed&investigator=investigator&device=SIM-MON-04&protocol=HL7&since={detected}&until={detected}"
    assert "Synthetic telemetry review" in auditor.get(filters).text
    assert "No matching investigation cases" in auditor.get(filters.replace("protocol=HL7", "protocol=AUTH")).text
    reopened = perform(investigator, url, "reopen", note="New experimental observations require another review.")
    assert "Reopened" in reopened
    stage(reopened, 80)
    with app.app_context():
        case = db.session.scalar(db.select(InvestigationCase))
        timeline = db.session.scalars(db.select(CaseActivity).order_by(CaseActivity.id)).all()
        audits = db.session.scalars(db.select(AuditRecord).where(AuditRecord.action.startswith("investigation."))).all()
        assert len(audits) == len(timeline) == 17
        assert sum(entry.action == "action_denied" for entry in timeline) == 4
        assert "review_approved" in [entry.action for entry in timeline]
        assert [entry.actor.username for entry in timeline if entry.action == "review_approved"] == ["reviewer"]
        assert case.reviewed_at is None and case.closed_at is None
        assert all(item.sha256 == sha256(item.content.encode()).hexdigest()
                   for item in db.session.scalars(db.select(CaseEvidence)))


def test_login_denial_has_no_user_attribution_and_standard_review(app):
    login(app, "investigator", password="incorrect test password")
    investigator = login(app, "investigator")
    with app.app_context():
        event = db.session.scalar(db.select(SecurityEvent))
        audit = db.session.get(AuditRecord, event.audit_id)
        assert event.classification == "auth.login_denied"
        assert event.protocol == "AUTH" and event.device_code is None
        assert audit.actor_id is None
        event_id = event.id
    assert "Application sign-in denied" in investigator.get("/security-events?protocol=AUTH").text
    url = open_case(investigator, [event_id], account_id(app, "investigator"), mode="standard")
    perform(investigator, url, "triage")
    perform(investigator, url, "start")
    perform(investigator, url, "evidence", kind="snapshot", event_id=event_id)
    page = perform(investigator, url, "compare", comparison="The linked sign-in decision contains no telemetry message.")
    assert "Message comparison applicability documented" in page
    perform(investigator, url, "findings", **FINDINGS)
    perform(investigator, url, "submit")
    stage(perform(investigator, url, "approve", note="Completed the configured standard workflow review."), 100)


def test_external_rejection_requires_preserved_original_and_received_copies(app):
    investigator = login(app, "investigator")
    headers, resource = signed_headers("different signing test fixture", "SIM-MON-01", 73)
    assert investigator.post(ENDPOINT, json=resource, headers=headers).status_code == 401
    with app.app_context():
        event = db.session.scalar(db.select(SecurityEvent))
        event_id = event.id
        assert event.device_code is None
    url = open_case(investigator, [event_id], account_id(app, "investigator"))
    assert "no retained trusted original and received pair" in investigator.get(url).text
    compare = "Compared the separately retained source and received copies for this event."
    assert "before comparing" in perform(investigator, url, "compare", comparison=compare)
    raw = b"Retained synthetic original fixture.\n"
    perform(investigator, url, "evidence", kind="original", event_id=event_id, label="Original copy",
            attachment=(BytesIO(raw), "original.hl7"))
    perform(investigator, url, "evidence", kind="received", event_id=event_id, label="Received copy",
            content="Retained synthetic received fixture with its own provenance.")
    stage(perform(investigator, url, "compare", comparison=compare), 60)
    with app.app_context():
        original = db.session.scalar(db.select(CaseEvidence).filter_by(kind="original"))
        assert original.sha256 == sha256(raw).hexdigest()


def test_security_event_backfill_preserves_legacy_records(tmp_path):
    app = make_app(tmp_path)
    with app.app_context():
        upgrade(revision="4d3e5edf0998")
        db.session.execute(text("INSERT INTO transmission (received_at, outcome, protocol) VALUES (1234, 'replay', 'HL7')"))
        db.session.execute(text("INSERT INTO integrity_event (transmission_id, reason, recorded_at) VALUES (1, 'replay', 1234)"))
        db.session.execute(text("INSERT INTO audit_record (action, occurred_at) VALUES ('auth.login_denied', 1235)"))
        db.session.commit()
        upgrade()
        rows = db.session.scalars(db.select(SecurityEvent).order_by(SecurityEvent.id)).all()
        assert [(row.classification, row.protocol) for row in rows] == [("replay", "HL7"), ("auth.login_denied", "AUTH")]
        assert db.session.get(Transmission, 1).outcome == "replay"
