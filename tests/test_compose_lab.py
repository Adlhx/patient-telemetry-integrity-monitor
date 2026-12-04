from time import time

from flask_migrate import upgrade

from medguard import create_app
from medguard.models import GeneratedReading, ServicePulse, VirtualDevice, db
from medguard.simulator import tick


def make_app(tmp_path):
    app = create_app({
        "TESTING": True, "SECRET_KEY": "phase-eight-session-fixture" * 2,
        "HMAC_KEY": "phase-eight-telemetry-fixture" * 2, "MANAGEMENT_ONLY": True,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'lab.sqlite'}",
    })
    with app.app_context():
        upgrade()
    return app


def test_management_health_rejects_external_ingestion_and_fixture_headers(tmp_path):
    client = make_app(tmp_path).test_client()
    assert client.get("/health").json == {"status": "ready"}
    result = client.post("/fhir/r4/Observation", json={}, headers={"Medguard-Experiment": "injected"})
    assert result.status_code == 404
    assert result.json["resourceType"] == "OperationOutcome"


def test_worker_partitions_independently_generate_demo_readings(tmp_path):
    app = make_app(tmp_path)
    devices = ("SIM-MON-04", "SIM-MON-05", "SIM-MON-06")
    now = int(time())
    with app.app_context():
        for code in devices:
            device = db.session.get(VirtualDevice, code)
            device.state, device.next_sample_at = "running", now
        db.session.commit()
        for shard in range(3):
            assert tick(now, shard) == 1
            assert db.session.get(ServicePulse, f"monitor-worker-{shard}").observed_at == now
        assert set(db.session.scalars(db.select(GeneratedReading.device_code))) == set(devices)
