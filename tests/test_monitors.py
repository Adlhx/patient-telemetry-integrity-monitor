from concurrent.futures import ThreadPoolExecutor
from time import time
from uuid import uuid4

import pytest
from flask_migrate import upgrade
from werkzeug.security import generate_password_hash

from medguard import create_app
from medguard.models import (
    Account, ControlLease, GeneratedReading, MonitorAccessEvent, MonitorView, SyntheticPatient, VirtualDevice, Ward, db,
)
from medguard.simulator import METRICS, synthetic_values, tick

PASSWORD = "synthetic monitor test password"
DEVICE = "SIM-MON-04"
SECOND = "SIM-MON-05"


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True, "SECRET_KEY": "monitor-session-fixture" * 2,
        "HMAC_KEY": "monitor-hmac-fixture" * 2,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'monitors.sqlite'}",
    })
    with app.app_context():
        upgrade()
        hashed = generate_password_hash(PASSWORD)
        for username, role in (("one", "lab-operator"), ("two", "lab-operator"),
                               ("viewer", "clinical-viewer"), ("admin", "administrator")):
            db.session.add(Account(
                username=username, role=role, password_hash=hashed,
            ))
        db.session.commit()
    return app


def csrf(client):
    with client.session_transaction() as session:
        return session["csrf"]


def sign_in(app, username):
    client = app.test_client()
    client.get("/login")
    result = client.post("/login", data={"username": username, "password": PASSWORD, "csrf": csrf(client)})
    assert result.status_code == 302
    assert client.get(f"/monitors/{DEVICE}").status_code == 200
    return client, str(uuid4())


def control(user, action, code=DEVICE, **fields):
    client, tab = user
    return client.post(
        f"/monitors/{code}/control",
        data={"csrf": csrf(client), "tab": tab, "action": action, "command_id": str(uuid4()),
              "confirm": "yes", "justification": "Authorised laboratory maintenance", **fields},
    )


def pulse(user, control=False, code=DEVICE):
    client, tab = user
    return client.post(
        f"/monitors/{code}/heartbeat",
        data={"csrf": csrf(client), "tab": tab, "keep_control": "1" if control else "0"},
    ).json


def test_two_independent_monitors_reset_and_verified_send(app):
    one, two = sign_in(app, "one"), sign_in(app, "two")
    for user, code, interval in [(one, DEVICE, 3), (two, SECOND, 7)]:
        assert control(user, "acquire", code).status_code == 200
        assert control(user, "interval", code, interval=interval).status_code == 200
    first = control(one, "start").json
    second = control(two, "start", SECOND).json
    assert first["verified"] == second["verified"] == {}
    assert set(first["generated"]) == set(METRICS)
    assert first["generated"] == synthetic_values(404, 0)
    assert second["generated"] == synthetic_values(505, 0)
    with app.app_context():
        due = db.session.get(VirtualDevice, DEVICE).next_sample_at
        db.session.remove()
        assert tick(due) == 1
    assert len(pulse(one)["history"]) == 2
    assert len(pulse(two, code=SECOND)["history"]) == 1
    assert control(one, "pause").json["state"] == "paused"
    assert control(two, "stop", SECOND).json["state"] == "stopped"
    with app.app_context():
        assert tick(due + 20) == 0
    assert control(one, "reset").json["generated"] == {}
    sent = control(one, "send").json
    assert sent["state"] == "stopped"
    assert sent["generated"] == sent["verified"] == first["generated"]
    assert sent["transmission"] == "Verified"
    assert pulse(two, code=SECOND)["verified"] == {}
    assert "Verified heart-rate history" in one[0].get("/").get_data(as_text=True)
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(GeneratedReading)) == 4


def test_racing_control_requests_and_admin_revoke(app):
    one, two, admin = (sign_in(app, name) for name in ("one", "two", "admin"))
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda user: control(user, "acquire").status_code, (one, two)))
    assert sorted(outcomes) == [200, 409]
    winner, loser = (one, two) if outcomes[0] == 200 else (two, one)
    assert control(loser, "start").status_code == 409
    assert control(winner, "revoke").status_code == 403
    assert control(admin, "revoke").json["controller"] is None
    assert control(loser, "acquire").status_code == 200
    assert control(loser, "release").json["controller"] is None
    with app.app_context():
        actions = set(db.session.scalars(db.select(MonitorAccessEvent.action)))
        assert {"control_acquired", "control_conflict", "control_released", "control_revoked"} <= actions


def test_viewer_and_lease_expiry_use_authenticated_sessions(app):
    one, viewer = sign_in(app, "one"), sign_in(app, "viewer")
    assert pulse(one)["viewers"] == ["one"]
    assert pulse(viewer)["viewers"] == ["one", "viewer"]
    assert control(viewer, "acquire").status_code == 403
    assert control(one, "acquire").json["controller"] == "one"
    # A second tab belonging to the same user cannot renew or operate the first tab's lease.
    other_tab = (one[0], str(uuid4()))
    assert control(other_tab, "start").status_code == 409
    with app.app_context():
        now = int(time())
        db.session.execute(db.update(MonitorView).values(expires_at=now - 1))
        db.session.execute(db.update(ControlLease).values(expires_at=now - 1))
        db.session.commit()
        tick(now)
        assert not db.session.scalars(db.select(MonitorView)).all()
        assert db.session.get(ControlLease, DEVICE) is None
        assert db.session.scalar(db.select(MonitorAccessEvent).filter_by(action="control_expired"))
    assert pulse(viewer)["viewers"] == ["viewer"]
    assert pulse(viewer)["controller"] is None
    assert control(one, "acquire").status_code == 200
    assert one[0].post("/logout", data={"csrf": csrf(one[0])}).status_code == 302
    assert pulse(viewer)["controller"] is None
    assert one[0].post(f"/monitors/{DEVICE}/heartbeat").status_code == 302


def test_admin_crud_and_access_filters(app):
    admin, viewer = sign_in(app, "admin"), sign_in(app, "viewer")
    client = admin[0]

    def edit(kind, target, **fields):
        return client.post(f"/inventory/{kind}/{target}", data={"csrf": csrf(client), **fields})

    assert viewer[0].get("/inventory/ward/new").status_code == 403
    assert edit("ward", "new", action="save", code="SIM-WARD-TEST", name="Test Ward").status_code == 303
    assert edit("patient", "new", action="save", code="SIM-PT-TEST", ward_code="SIM-WARD-TEST").status_code == 303
    assert edit("device", "new", action="save", code="SIM-MON-TEST", patient_code="SIM-PT-TEST",
                seed=45, interval_seconds=8).status_code == 303
    response = client.get("/hospital")
    assert all(name in response.text for name in ("Intensive Care Unit", "Emergency Department", "General Ward",
                                                    "High Dependency Unit", "Test Ward", "SIM-MON-TEST"))
    assert edit("ward", "SIM-WARD-TEST", action="save", name="Renamed Ward").status_code == 303
    assert edit("device", "SIM-MON-TEST", action="save", patient_code="SIM-PT-04", seed=46, justification="Update the synthetic lab settings",
                interval_seconds=9).status_code == 303
    assert edit("patient", "SIM-PT-TEST", action="delete", confirm="yes", justification="Remove temporary test inventory").status_code == 303
    assert edit("ward", "SIM-WARD-TEST", action="delete", confirm="yes", justification="Remove temporary test inventory").status_code == 303
    assert edit("device", "SIM-MON-TEST", action="delete", confirm="yes", justification="Remove temporary test inventory").status_code == 303
    assert client.get("/monitors/SIM-MON-TEST").status_code == 404
    with app.app_context():
        assert db.session.get(Ward, "SIM-WARD-TEST") is None
        assert db.session.get(SyntheticPatient, "SIM-PT-TEST") is None
        assert db.session.get(VirtualDevice, "SIM-MON-TEST").archived
    filtered = client.get("/monitor-access?ward=SIM-WARD-ICU&device=SIM-MON-04&user=viewer&kind=view")
    assert filtered.status_code == 200 and "Page opened" in filtered.text
    assert "No matching active sessions" in filtered.text
    assert "No matching access events" in client.get("/monitor-access?since=2099-01-01T00:00").text
