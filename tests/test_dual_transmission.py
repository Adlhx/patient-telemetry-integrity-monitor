import json
import socket
from http.client import HTTPConnection
from threading import Thread
from time import time, time_ns
from uuid import uuid4

import pytest
from flask_migrate import upgrade
from werkzeug.serving import make_server
from werkzeug.security import generate_password_hash

from medguard import create_app
from medguard.mllp import Receiver, encode_oru, frame, receive_frame, send
from medguard.models import Account, Transmission, VerifiedObservation, db
from medguard.simulator import synthetic_values
from medguard.telemetry import ENDPOINT, panel_request, reading_values, signature

KEY = "phase-three-transport-test-fixture" * 2
DEVICE = "SIM-MON-04"
PATIENT = "SIM-PT-04"
VALUES = synthetic_values(404, 0)


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True, "SECRET_KEY": "phase-three-session-test-fixture" * 2,
        "HMAC_KEY": KEY, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'dual.sqlite'}",
    })
    with app.app_context():
        upgrade()
        db.session.add(Account(username="auditor", role="auditor", password_hash=generate_password_hash("lab-test-passphrase")))
        db.session.commit()
    return app


@pytest.fixture
def paths(app):
    with Receiver(app, "127.0.0.1", 0) as tcp:
        http = make_server("127.0.0.1", 0, app)
        threads = [Thread(target=server.serve_forever, daemon=True) for server in (tcp, http)]
        for thread in threads:
            thread.start()
        try:
            yield tcp.server_address[1], http.server_port
        finally:
            for server in (tcp, http):
                server.shutdown()
            for thread in threads:
                thread.join(timeout=5)
            http.server_close()


def post(port, headers, resource):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("POST", ENDPOINT, body=json.dumps(resource).encode(), headers=headers)
        with connection.getresponse() as response:
            return response.status, json.loads(response.read()), response.getheader("Location")
    finally:
        connection.close()


def test_same_readings_over_real_mllp_and_http(app, paths):
    tcp, http = paths
    now, sequence = int(time()), time_ns()
    hl7_id, fhir_id = str(uuid4()), str(uuid4())
    raw = encode_oru(KEY, DEVICE, PATIENT, VALUES, now, sequence, hl7_id)
    # Split both markers across socket reads. The server must reassemble the frame.
    packet = frame(raw)
    with socket.create_connection(("127.0.0.1", tcp), timeout=5) as connection:
        for chunk in (packet[:1], packet[1:-1], packet[-1:]):
            connection.sendall(chunk)
        ack = receive_frame(connection).decode()
        assert f"MSA|AA|{hl7_id.replace('-', '')[:20]}|" in ack
    headers, resource = panel_request(KEY, DEVICE, PATIENT, VALUES, now, sequence + 1, fhir_id)
    status, result, location = post(http, headers, resource)
    assert status == 201
    assert result["id"] == fhir_id
    assert location == f"{ENDPOINT}/{fhir_id}"
    with app.app_context():
        hl7 = db.session.get(VerifiedObservation, hl7_id)
        fhir = db.session.get(VerifiedObservation, fhir_id)
        assert hl7.resource == fhir.resource
        assert reading_values(hl7.resource) == VALUES
        events = db.session.scalars(db.select(Transmission).order_by(Transmission.id)).all()
        assert [event.protocol for event in events] == ["HL7", "FHIR"]
        assert all(event.sender == DEVICE and event.processing_us > 0 and event.sent_at == now for event in events)
        assert events[0].destination.endswith(f":{tcp}")
        assert events[0].response_summary.startswith("ACK AA")
        assert events[1].response_summary == "HTTP 201 Observation"

    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    assert client.post("/login", data={"csrf": csrf, "username": "auditor",
                                       "password": "lab-test-passphrase"}).status_code == 302
    assert client.get(f"{ENDPOINT}/{hl7_id}").json["id"] == hl7_id
    activity = client.get("/transmissions?feed=1&protocol=HL7").json
    assert [entry["protocol"] for entry in activity["entries"]] == ["HL7"]
    assert hl7_id in client.get(activity["entries"][0]["href"]).text


def test_real_paths_reject_invalid_authentication_stale_and_replays(app, paths):
    tcp, http = paths
    now, sequence = int(time()), time_ns()
    hl7_id = str(uuid4())
    valid = encode_oru(KEY, DEVICE, PATIENT, VALUES, now, sequence, hl7_id)
    altered = valid.replace(b"||SYNTHETIC", b"||SYNTHETIC-CHANGE", 1)
    assert send(altered, hl7_id, tcp) == ("AR", "HMAC mismatch")
    assert send(valid, hl7_id, tcp)[0] == "AA"
    assert send(valid, hl7_id, tcp) == ("AE", "Duplicate or out-of-order")

    for sender, key, stamp, expected in [
        (DEVICE, KEY, now - 121, "Outside freshness window"),
        ("SIM-MON-99", KEY, now, "Invalid sender credentials"),
        (DEVICE, "independent fixture key", now, "HMAC mismatch"),
    ]:
        message_id = str(uuid4())
        payload = encode_oru(key, sender, PATIENT, VALUES, stamp, sequence + 1, message_id)
        assert send(payload, message_id, tcp) == ("AR", expected)

    headers, repeated_id_resource = panel_request(KEY, DEVICE, PATIENT, VALUES, now, sequence + 9, hl7_id)
    assert post(http, headers, repeated_id_resource)[0] == 409  # IDs are shared across the two receivers.
    fhir_id = str(uuid4())
    headers, resource = panel_request(KEY, DEVICE, PATIENT, VALUES, now, sequence + 9, fhir_id)
    changed = {**resource, "status": "preliminary"}
    assert post(http, headers, changed)[0] == 401
    incomplete = {key: value for key, value in resource.items() if key != "status"}
    headers["X-MedGuard-Signature"] = signature(KEY, DEVICE, fhir_id, now, sequence + 9, incomplete, "2")
    assert post(http, headers, incomplete)[0] == 400
    stale_headers, stale = panel_request(KEY, DEVICE, PATIENT, VALUES, now - 121, sequence + 10, str(uuid4()))
    assert post(http, stale_headers, stale)[0] == 422
    unknown_headers, unknown = panel_request(KEY, "SIM-MON-99", PATIENT, VALUES, now, sequence + 11, str(uuid4()))
    assert post(http, unknown_headers, unknown)[0] == 401
    assert post(http, {}, resource)[0] == 400

    with app.app_context():
        observations = db.session.scalars(db.select(VerifiedObservation)).all()
        assert [observation.message_id for observation in observations] == [hl7_id]
        rejected = db.session.scalars(db.select(Transmission).filter(Transmission.outcome != "verified")).all()
        assert len(rejected) == 11
        assert {event.outcome for event in rejected} == {"credentials", "signature", "replay", "stale", "invalid"}


def test_mllp_rejects_missing_frame_start(app, paths):
    tcp, _ = paths
    with socket.create_connection(("127.0.0.1", tcp), timeout=5) as connection:
        connection.sendall(b"MSH|unframed\r")
        assert b"MSA|AR|UNKNOWN|" in receive_frame(connection)
    with app.app_context():
        event = db.session.scalar(db.select(Transmission))
        assert event.protocol == "HL7" and event.outcome == "invalid"
