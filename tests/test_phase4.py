from uuid import uuid4
import re
from time import time

import pytest
from flask_migrate import upgrade
from werkzeug.security import generate_password_hash

from medguard import create_app
from medguard.fixture_gateway import SCENARIOS
from medguard.models import Account, IntegrityEvent, SecurityEvent, SimulationRun, Transmission, VerifiedObservation, db
from medguard.simulator import mark_service

KEY = "phase-four-test-signing-key" * 2
PASSWORD = "phase-four local test login"

EXPECTED = {
    "normal": ["verified"], "heart-rate": ["signature"], "spo2": ["signature"],
    "device": ["signature"], "timestamp": ["signature"], "corrupt": ["invalid"],
    "missing-hmac": ["signature"], "invalid-hmac": ["signature"], "replay": ["verified", "replay"],
    "delay": ["stale"], "drop": ["dropped"], "reorder": ["verified", "replay"],
}


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True, "SECRET_KEY": "phase-four-test-session" * 2, "HMAC_KEY": KEY,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'phase4.sqlite'}",
    })
    with app.app_context():
        upgrade()
        hashed = generate_password_hash(PASSWORD)
        db.session.add_all([
            Account(username="operator", password_hash=hashed, role="lab-operator"),
            Account(username="viewer", password_hash=hashed, role="clinical-viewer"),
        ])
        db.session.commit()
    return app


def login(app, username):
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    assert client.post("/login", data={"csrf": csrf, "username": username, "password": PASSWORD}).status_code == 302
    return client


def run_scenario(client, protocol, scenario, confirm="yes"):
    client.get("/tamper-lab")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    return client.post("/tamper-lab", data={"csrf": csrf, "monitor": "SIM-MON-04", "protocol": protocol,
                                           "scenario": scenario, "confirm": confirm, "command_id": str(uuid4())})


@pytest.mark.parametrize("protocol", ["FHIR", "HL7"])
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_every_scenario_through_both_protocol_verifiers(app, protocol, scenario):
    client = login(app, "operator")
    response = run_scenario(client, protocol, scenario)
    assert response.status_code == 303
    html = client.get(response.location).text
    assert "Original trusted fixture" in html
    assert "Transmitted data" in html
    assert "Received data" in html
    assert KEY not in html
    with app.app_context():
        run = db.session.scalar(db.select(SimulationRun))
        assert run.protocol == protocol
        assert [entry["outcome"] for entry in run.attempts] == EXPECTED[scenario]
        events = db.session.scalars(db.select(Transmission).filter_by(simulation_id=run.id).order_by(Transmission.id)).all()
        assert [event.outcome for event in events] == [outcome for outcome in EXPECTED[scenario] if outcome != "dropped"]
        assert all(event.protocol == protocol and event.source == "Controlled fixture gateway" for event in events)
        detections = db.session.scalars(db.select(SecurityEvent).order_by(SecurityEvent.id)).all()
        assert [event.classification for event in detections] == [
            result for result in EXPECTED[scenario] if result not in {"verified", "dropped"}
        ]
        accepted = db.session.scalars(db.select(VerifiedObservation)).all()
        assert len(accepted) == EXPECTED[scenario].count("verified")
        if scenario == "drop":
            assert run.attempts[0]["received"] is None
            assert db.session.scalar(db.select(IntegrityEvent)) is None
        else:
            for entry in run.attempts:
                assert entry["received"] == entry["transmitted"]
        if scenario in {"heart-rate", "spo2"}:
            key = scenario.replace("-", "_")
            assert run.attempts[0]["changes"] == [key]
            assert run.attempts[0]["original"]["values"][key] != run.attempts[0]["received"]["values"][key]
        if scenario == "delay":
            assert run.attempts[0]["simulated_age"] == 121
        if scenario == "reorder":
            assert run.attempts[0]["original"]["sequence"] > run.attempts[1]["original"]["sequence"]
        if scenario == "replay":
            assert run.attempts[0]["original"] == run.attempts[1]["original"]


def test_topology_uses_observed_services_and_authenticated_sessions(app):
    operator = login(app, "operator")
    viewer = login(app, "viewer")
    assert viewer.get("/tamper-lab").status_code == 403
    assert run_scenario(operator, "HL7", "drop", confirm="").status_code == 400
    page = operator.get("/device-network?node=hl7")
    assert page.status_code == 200 and "No heartbeat recorded" in page.text
    with app.app_context():
        mark_service("mllp-receiver", int(time()))
        db.session.commit()
    assert "Recent heartbeat" in operator.get("/device-network?node=hl7").text
    assert run_scenario(operator, "HL7", "drop").status_code == 303
    assert run_scenario(operator, "HL7", "spo2").status_code == 303
    gateway = operator.get("/device-network?node=gateway")
    assert "1 dropped" in gateway.text and "1 rejected" in gateway.text
    monitor_view = operator.get("/monitors/SIM-MON-04").text
    tab = re.search(r'data-tab="([^"]+)"', monitor_view)[1]
    with operator.session_transaction() as session:
        headers = {"csrf": session["csrf"], "tab": tab}
    assert operator.post("/monitors/SIM-MON-04/heartbeat", data=headers).status_code == 200
    assert operator.post("/monitors/SIM-MON-04/control", data={**headers, "action": "acquire", "command_id": str(uuid4())}).status_code == 200
    assert operator.post("/monitors/SIM-MON-04/control",
                         data={**headers, "action": "interval", "command_id": str(uuid4()), "interval": "9"}).status_code == 200
    details = operator.get("/device-network?node=monitor:SIM-MON-04").text
    assert "Active authenticated viewers</dt><dd>operator" in details
    assert "Active controller</dt><dd>operator" in details
    assert "interval updated" in details
    assert "3 → 9" in details
