from concurrent.futures import ThreadPoolExecutor
from time import time
from uuid import uuid4

import pytest
from flask_migrate import upgrade
from werkzeug.security import generate_password_hash

from medguard import create_app
from medguard.models import Account, LoginSession, Transmission, VerifiedObservation, db
from medguard.telemetry import ENDPOINT, observation, signature, signed_headers

KEY = "telemetry-test-fixture-only" * 2
MONITOR = "SIM-MON-01"
PASSWORD = "synthetic password for tests"


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "session-test-fixture-only" * 2,
        "HMAC_KEY": KEY,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'lab.sqlite'}",
    })
    with app.app_context():
        upgrade()
        hashed = generate_password_hash(PASSWORD)
        db.session.add_all([
            Account(username="analyst", password_hash=hashed, role="security-analyst"),
            Account(username="viewer", password_hash=hashed, role="clinical-viewer"),
        ])
        db.session.commit()
    return app


def csrf(client):
    with client.session_transaction() as session:
        return session["csrf"]


def login(client, username="analyst"):
    assert client.get("/login").status_code == 200
    assert client.post("/login", data={
        "username": username, "password": PASSWORD, "csrf": csrf(client),
    }).status_code == 302


def test_verified_observation_reaches_overview_and_fhir_read(app):
    client = app.test_client()
    headers, resource = signed_headers(KEY, MONITOR, 73)
    result = client.post(ENDPOINT, json=resource, headers=headers)
    assert result.status_code == 201
    assert result.mimetype == "application/fhir+json"
    assert client.get(result.location).status_code == 401
    login(client, "viewer")
    assert client.get(result.location).json["id"] == headers["X-MedGuard-ID"]
    html = client.get("/").get_data(as_text=True)
    assert "NOT FOR CLINICAL USE" in html
    assert 'class="vital">73<' in html
    assert "Last verified" in html
    assert client.get("/transmissions").status_code == 403


def test_failed_integrity_leaves_last_verified_reading(app):
    client = app.test_client()
    headers, resource = signed_headers(KEY, MONITOR, 71)
    assert client.post(ENDPOINT, json=resource, headers=headers).status_code == 201
    headers, resource = signed_headers("independent test secret", MONITOR, 90)
    assert client.post(ENDPOINT, json=resource, headers=headers).status_code == 401
    login(client)
    assert 'class="vital">71<' in client.get("/").get_data(as_text=True)
    assert "HMAC mismatch" in client.get("/transmissions?outcome=signature").get_data(as_text=True)
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(VerifiedObservation)) == 1
        last = db.session.scalar(db.select(Transmission).order_by(Transmission.id.desc()).limit(1))
        assert last.outcome == "signature"
        assert last.sender is None


def test_concurrent_duplicate_only_accepts_once(app):
    headers, resource = signed_headers(KEY, MONITOR, 75)

    def send(_):
        return app.test_client().post(ENDPOINT, json=resource, headers=headers).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(send, range(2))) == [201, 409]
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(Transmission)) == 2


@pytest.mark.parametrize(("offset", "sequence", "expected"), [(-121, 2, 422), (121, 2, 422), (0, 1, 409)])
def test_freshness_and_sequence(app, offset, sequence, expected):
    client = app.test_client()
    headers, resource = signed_headers(KEY, MONITOR, 75)
    assert client.post(ENDPOINT, json=resource, headers=headers).status_code == 201
    sent_at = int(time()) + offset
    message_id = str(uuid4())
    resource = observation(MONITOR, 74, sent_at)
    headers.update({
        "X-MedGuard-ID": message_id, "X-MedGuard-Time": str(sent_at),
        "X-MedGuard-Sequence": str(sequence),
        "X-MedGuard-Signature": signature(KEY, MONITOR, message_id, sent_at, sequence, resource),
    })
    assert client.post(ENDPOINT, json=resource, headers=headers).status_code == expected


def test_malformed_and_large_messages_are_logged(app):
    client = app.test_client()
    headers, _ = signed_headers(KEY, MONITOR, 75)
    assert client.post(ENDPOINT, headers=headers, data='{"a":1,"a":2}').status_code == 400
    assert client.post(ENDPOINT, headers=headers, data=" " * 9000).status_code == 413
    with app.app_context():
        assert [event.outcome for event in db.session.scalars(db.select(Transmission))] == ["invalid", "invalid"]


def test_server_side_logout_and_csrf(app):
    client = app.test_client()
    assert client.get("/").status_code == 302
    assert client.post("/login", data={"username": "analyst", "password": PASSWORD}).status_code == 400
    login(client)
    assert client.get("/").status_code == 200
    assert client.post("/logout", data={"csrf": csrf(client)}).status_code == 302
    with app.app_context():
        assert db.session.scalar(db.select(LoginSession)) is None
    assert client.get("/").status_code == 302


def test_expired_server_side_session(app):
    client = app.test_client()
    login(client)
    with app.app_context():
        stored = db.session.scalar(db.select(LoginSession))
        stored.expires_at = int(time()) - 1
        db.session.commit()
    assert client.get("/").status_code == 302
