"""Fixed container entry points for the synthetic Compose lab."""
import argparse
import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from fcntl import LOCK_EX, flock
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from signal import SIGTERM, signal
from threading import Event
from time import time, time_ns
from uuid import uuid4

from werkzeug.exceptions import NotFound

from . import create_app
from .mllp import encode_oru, exchange_ack, parse_ack
from .models import ServicePulse, VirtualDevice, db
from .safeguards import audit
from .simulator import begin_write, mark_service, synthetic_values
from .tamper import run_gateway
from .telemetry import ENDPOINT, panel_request

DEMO_DEVICES = ("SIM-MON-04", "SIM-MON-05", "SIM-MON-06")
STATE_FILE = Path("/tmp/medguard-sender-ready")
DATABASE = "file:/lab/instance/medguard.sqlite?mode=ro"


def create_receiver_app():
    return create_app({"SECRET_KEY": secrets.token_urlsafe(48)})


def create_worker_app():
    # Workers do not sign telemetry or expose HTTP. Ephemeral values satisfy the factory configuration.
    return create_app({"SECRET_KEY": secrets.token_urlsafe(48), "HMAC_KEY": secrets.token_urlsafe(48)})


def create_fhir_app():
    app = create_receiver_app()
    app.config["TRUSTED_HOSTS"] = ["127.0.0.1", "localhost", "fhir-receiver"]
    handler = app.wsgi_app

    def only_receiver(environ, start_response):
        route = (environ.get("REQUEST_METHOD"), environ.get("PATH_INFO"))
        if route == ("GET", "/health"):
            with app.app_context():
                mark_service("fhir-receiver", int(time()))
                db.session.commit()
        if route in {("POST", ENDPOINT), ("GET", "/health")}:
            return handler(environ, start_response)
        return NotFound()(environ, start_response)

    app.wsgi_app = only_receiver
    return app


def rows():
    with sqlite3.connect(DATABASE, uri=True) as connection:
        return connection.execute("""
            SELECT d.code, d.patient_code, d.seed, r.id, r."values"
            FROM virtual_device d
            LEFT JOIN generated_reading r ON r.id = (
                SELECT max(g.id) FROM generated_reading g WHERE g.device_code = d.code AND g.run = d.run
            )
            WHERE d.code IN (?, ?, ?) AND d.archived = 0 ORDER BY d.code
        """, DEMO_DEVICES).fetchall()


def signed(protocol, sender, patient, values, stamp, sequence, message_id, key):
    if protocol == "FHIR":
        headers, resource = panel_request(key, sender, patient, values, stamp, sequence, message_id)
        return {"headers": headers, "body": json.dumps(resource)}
    return {"body": encode_oru(key, sender, patient, values, stamp, sequence, message_id).decode("ascii")}


def deliver(protocol, fixture, message_id):
    if protocol == "HL7":
        ack = exchange_ack(fixture["body"].encode("ascii"), 2575, host="mllp-receiver")
        code, _ = parse_ack(ack, message_id)
        return f"ACK {code}"
    connection = HTTPConnection("fhir-receiver", 8001, timeout=5)
    try:
        connection.request("POST", ENDPOINT, fixture["body"], fixture["headers"])
        with connection.getresponse() as response:
            response.read()
            return f"HTTP {response.status}"
    finally:
        connection.close()


def demo_exchange(protocol, device, patient, values, key):
    # Reuse the exact signed fixture for replay. The gateway receives no key material.
    message_id = str(uuid4())
    fixture = signed(protocol, device, patient, values, int(time()), time_ns(), message_id, key)
    modified = run_gateway(protocol, "heart-rate", [fixture])[0][1]
    missing = run_gateway(protocol, "missing-hmac", [fixture])[0][1]
    invalid = run_gateway(protocol, "invalid-hmac", [fixture])[0][1]
    expected = ("ACK AA", "ACK AR", "ACK AR", "ACK AR", "ACK AE") if protocol == "HL7" else (
        "HTTP 201", "HTTP 401", "HTTP 401", "HTTP 401", "HTTP 409",
    )
    passed = True
    for (label, payload), target in zip((
        ("normal", fixture), ("modified", modified), ("missing HMAC", missing),
        ("invalid HMAC", invalid), ("replay", fixture),
    ), expected, strict=True):
        result = deliver(protocol, payload, message_id)
        print(f"{protocol} {device} {label}: {result}", flush=True)
        passed &= result == target
    return passed


@contextmanager
def sender_lock():
    # A CLI demonstration and the automatic sender share this container-local lock.
    with Path("/tmp/medguard-sender.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        yield


def sender(key):
    stopped = Event()
    signal(SIGTERM, lambda *_: stopped.set())
    last_seen = {code: reading for code, _, _, reading, _ in rows()}
    demo = os.environ.get("MEDGUARD_DEMO") == "1" and os.environ.get("MEDGUARD_RESEARCH_MODE", "1") == "0"
    while not stopped.is_set():
        try:
            with sender_lock():
                for code, patient, _, reading, values in rows():
                    if not demo or reading is None or last_seen.get(code) == reading:
                        continue
                    last_seen[code] = reading
                    for protocol in ("FHIR", "HL7"):
                        message_id = str(uuid4())
                        fixture = signed(protocol, code, patient, json.loads(values), int(time()), time_ns(), message_id, key)
                        print(f"{protocol} {code} {deliver(protocol, fixture, message_id)}", flush=True)
            STATE_FILE.touch()
        except (OSError, ValueError, HTTPException, sqlite3.Error) as error:
            print(f"Sender step failed: {type(error).__name__}", flush=True)
        stopped.wait(2)


def demo_start():
    if os.environ.get("MEDGUARD_DEMO") != "1" or os.environ.get("MEDGUARD_RESEARCH_MODE", "1") != "0":
        return
    with create_app().app_context():
        begin_write()
        if db.session.get(ServicePulse, "demo-initialized") is not None:
            return
        now = int(time())
        started = []
        for code in DEMO_DEVICES:
            device = db.session.get(VirtualDevice, code)
            if device and not device.archived and device.state == "stopped":
                device.state = "running"
                device.next_sample_at = now
                started.append(code)
        mark_service("demo-initialized", now)
        audit("lab.demo_initialized", None, now, devices=started)
        db.session.commit()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["sender", "demo", "demo-start", "health-pulse", "health-sender"])
    parser.add_argument("name", nargs="?")
    args = parser.parse_args()
    if args.action == "health-pulse":
        with sqlite3.connect(DATABASE, uri=True) as connection:
            pulse = connection.execute("SELECT observed_at FROM service_pulse WHERE name = ?", (args.name,)).fetchone()
        return 0 if pulse and 0 <= time() - pulse[0] < 15 else 1
    if args.action == "health-sender":
        return 0 if STATE_FILE.exists() and time() - STATE_FILE.stat().st_mtime < 20 else 1
    if args.action == "demo-start":
        demo_start()
        return 0
    key = os.environ["MEDGUARD_HMAC_KEY"]
    if args.action == "sender":
        sender(key)
        return 0
    if os.environ.get("MEDGUARD_RESEARCH_MODE", "1") != "0":
        parser.error("Legacy demonstration is disabled in secondary-data research mode.")
    with create_receiver_app().app_context(), sender_lock():
        samples = rows()
        if not samples:
            return 1
        results = []
        for code, patient, seed, _, values in samples:
            for protocol in ("HL7", "FHIR"):
                results.append(demo_exchange(protocol, code, patient, json.loads(values) if values else synthetic_values(seed, 0), key))
        return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
