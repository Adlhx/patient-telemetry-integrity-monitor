import hashlib
import io
from time import time
from uuid import uuid4

import pytest
from flask_migrate import upgrade
from werkzeug.security import generate_password_hash

from medguard import create_app
from medguard.models import (
    Account, DatasetObservation, DatasetReplay, SecondaryDataset,
    SimulationRun, Transmission, VerifiedObservation, db,
)
from medguard.simulator import tick
from medguard.telemetry import ENDPOINT, signed_headers

NAME = "bidmc_01_Numerics.csv"
RAW = b"Time [s], HR, PULSE, RESP, SpO2\n0,94,93,25,97\n1,NaN,94,26,\n2,96,NaN,27,98\n"
PASSWORD = "local dataset test credential"


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True, "SECRET_KEY": "bidmc-session-test-secret" * 2,
        "HMAC_KEY": "bidmc-transmission-test-secret" * 2,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'secondary.sqlite'}",
        "RESEARCH_MODE": True, "BIDMC_CHECKSUMS": {NAME: hashlib.sha256(RAW).hexdigest()},
    })
    with app.app_context():
        upgrade()
        for username, role in (("operator", "lab-operator"), ("viewer", "clinical-viewer")):
            db.session.add(Account(username=username, role=role, password_hash=generate_password_hash(PASSWORD)))
        db.session.commit()
    return app


def login(app, username="operator"):
    client = app.test_client()
    client.get("/login")
    assert client.post("/login", data={"username": username, "password": PASSWORD, "csrf": csrf(client)}).status_code == 302
    client.get("/")
    return client


def csrf(client):
    with client.session_transaction() as session:
        return session["csrf"]


def upload(client, raw=RAW, name=NAME):
    return client.post("/datasets/upload", data={
        "csrf": csrf(client), "type": "bidmc", "recording": (io.BytesIO(raw), name),
    }, follow_redirects=True)


def assign(client, protocol="FHIR", device="SIM-MON-01"):
    return client.post("/datasets/1/assign", data={
        "csrf": csrf(client), "monitor": device, "speed": "1", "row": "1", "protocol": protocol,
    })


def command(client, tab, action):
    return client.post("/monitors/SIM-MON-01/control", data={
        "csrf": csrf(client), "tab": tab, "command_id": str(uuid4()), "action": action,
    })


def test_upload_validation_and_duplicate_import(app):
    client = login(app)
    assert "Expected columns" in upload(client, b"time,anything\n0,1").text
    assert "Choose one original" in upload(client, name="bidmc_01_Numerics.exe").text
    assert "Checksum differs" in upload(client, RAW.replace(b",94,", b",40,", 1)).text
    assert upload(client, b"x" * 300_000).status_code == 413
    assert "Validated and imported" in upload(client).text
    assert "No duplicate rows" in upload(client).text
    viewer = login(app, "viewer")
    assert viewer.get("/datasets").status_code == 403
    assert upload(viewer).status_code == 403
    with app.app_context():
        record = db.session.scalar(db.select(SecondaryDataset))
        assert record.raw == RAW and record.valid_count == 3
        reading = db.session.scalar(db.select(DatasetObservation).filter_by(row_number=2))
        assert reading.values == {"pulse_rate": 94.0, "respiratory_rate": 26.0}
        assert db.session.scalar(db.select(db.func.count()).select_from(DatasetObservation)) == 3


@pytest.mark.parametrize("protocol", ["HL7", "FHIR"])
def test_replay_and_real_authenticated_delivery(app, protocol):
    client = login(app)
    upload(client)
    assert assign(client, protocol).status_code == 303
    tab = str(uuid4())
    assert command(client, tab, "acquire").status_code == 200
    started = command(client, tab, "start").json
    assert started["replay"]["row"] == 1 and started["generated"]["heart_rate"] == 94
    assert command(client, tab, "send").json["verified"]["pulse_rate"] == 93
    assert command(client, tab, "pause").json["state"] == "paused"
    with app.app_context():
        tick(time() + 2)
        assert db.session.get(DatasetReplay, "SIM-MON-01").current_row == 1
    resumed = command(client, tab, "start").json
    assert resumed["replay"]["row"] == 2
    assert "heart_rate" not in resumed["generated"]
    with app.app_context():
        tick(time() + 2)
        replay = db.session.get(DatasetReplay, "SIM-MON-01")
        assert replay.current_row == 3
        assert db.session.scalar(db.select(Transmission)).source_row_id is not None
        accepted = db.session.scalar(db.select(VerifiedObservation))
        assert accepted.resource["extension"]
    dashboard = client.get("/").text
    assert "PhysioNet Secondary Data Replay" not in dashboard
    assert "Dataset and transmission summary" in dashboard


def test_secondary_tamper_uses_copy_and_legacy_rejected(app):
    client = login(app)
    upload(client)
    assign(client)
    headers, resource = signed_headers(app.config["HMAC_KEY"], "SIM-MON-01", 77)
    assert client.post(ENDPOINT, headers=headers, json=resource).status_code == 400
    for scenario in ("heart-rate", "replay"):
        result = client.post("/tamper-lab", data={
            "csrf": csrf(client), "monitor": "SIM-MON-01", "scenario": scenario, "protocol": "HL7",
            "confirm": "yes", "command_id": str(uuid4()),
        })
        assert result.status_code == 303
    with app.app_context():
        assert db.session.get(SecondaryDataset, 1).raw == RAW
        runs = db.session.scalars(db.select(SimulationRun).order_by(SimulationRun.id)).all()
        assert runs[0].attempts[0]["outcome"] == "signature"
        assert runs[0].attempts[0]["original"]["values"]["heart_rate"] == 94
        assert [attempt["outcome"] for attempt in runs[1].attempts] == ["verified", "replay"]


def test_independent_recordings_loop_and_keep_original_lineage(app):
    client = login(app)
    upload(client)
    for monitor_code in ("SIM-MON-01", "SIM-MON-02"):
        assert client.post("/datasets/1/assign", data={
            "csrf": csrf(client), "monitor": monitor_code, "speed": "2", "row": "2",
            "protocol": "FHIR", "loop": "yes",
        }).status_code == 303
    first = str(uuid4())
    assert command(client, first, "acquire").status_code == 200
    assert command(client, first, "start").json["replay"]["row"] == 2
    with app.app_context():
        p1 = db.session.get(DatasetReplay, "SIM-MON-01")
        first_due = p1.due_at
        tick(first_due + 0.01)
        tick(first_due + 1)
        assert db.session.get(DatasetReplay, "SIM-MON-01").current_row == 2
        assert db.session.get(DatasetReplay, "SIM-MON-02").current_row is None
        assert db.session.get(SecondaryDataset, 1).raw == RAW


def test_local_folder_import_and_random_start(app, tmp_path):
    with app.app_context():
        db.session.add(Account(username="admin", role="administrator", password_hash=generate_password_hash(PASSWORD)))
        db.session.commit()
    for monitor in ("SIM-MON-01", "SIM-MON-02", "SIM-MON-03"):
        folder = tmp_path / "inbox" / monitor
        folder.mkdir(parents=True)
        (folder / NAME).write_bytes(RAW)
    result = app.test_cli_runner().invoke(
        args=["datasets", "import-folder", str(tmp_path / "inbox"), "--as-admin", "admin"],
    )
    assert result.exit_code == 0, result.output
    assert "imported" in result.output and result.output.count("already stored") == 2
    client = login(app)
    response = client.post("/datasets/1/assign", data={
        "csrf": csrf(client), "monitor": "SIM-MON-01", "speed": "1", "row": "1",
        "offset": "2", "random_start": "yes", "protocol": "FHIR",
    })
    assert response.status_code == 303
    with app.app_context():
        assert db.session.get(DatasetReplay, "SIM-MON-01").first_row == 3
        assert db.session.get(DatasetReplay, "SIM-MON-02") is None
