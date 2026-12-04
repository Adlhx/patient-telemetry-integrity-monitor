import argparse
import hashlib
import hmac
import json
import os
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException
from time import time, time_ns
from uuid import UUID, uuid4

from dotenv import load_dotenv
from flask import Blueprint, Response, current_app, g, request, url_for
from sqlalchemy import func, text
from werkzeug.exceptions import RequestEntityTooLarge

from .catalogue import MONITORS
from .models import IntegrityEvent, Transmission, VerifiedObservation, db

telemetry = Blueprint("telemetry", __name__)
ENDPOINT = "/fhir/r4/Observation"
OUTCOMES = {
    "verified": "Verified",
    "invalid": "Invalid message",
    "signature": "HMAC mismatch",
    "stale": "Outside freshness window",
    "replay": "Duplicate or out-of-order",
}
FRESHNESS_SECONDS = 120


def observation(sender: str, value: int, sent_at: int) -> dict:
    return {
        "resourceType": "Observation",
        "status": "final",
        "category": [{"coding": [{
            "system": "http://terminology.hl7.org/CodeSystem/observation-category",
            "code": "vital-signs",
        }]}],
        "code": {"coding": [{"system": "http://loinc.org", "code": "8867-4", "display": "Heart rate"}]},
        "subject": {"reference": f"Patient/{MONITORS[sender][1]}"},
        "device": {"reference": f"Device/{sender}"},
        "effectiveDateTime": datetime.fromtimestamp(sent_at, UTC).isoformat(),
        "valueQuantity": {"value": value, "unit": "beats/minute", "system": "http://unitsofmeasure.org", "code": "/min"},
    }


def signature(key: str, sender: str, message_id: str, sent_at: int, sequence: int, resource: dict) -> str:
    payload = {
        "protocol": "medguard-fhir-r4-v1",
        "sender": sender,
        "message_id": message_id,
        "sent_at": sent_at,
        "sequence": sequence,
        "observation": resource,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hmac.new(key.encode(), canonical.encode(), hashlib.sha256).hexdigest()


def signed_headers(key: str, sender: str, value: int) -> tuple[dict, dict]:
    sent_at = int(time())
    sequence = time_ns()
    message_id = str(uuid4())
    resource = observation(sender, value, sent_at)
    return {
        "Content-Type": "application/fhir+json",
        "X-MedGuard-Sender": sender,
        "X-MedGuard-ID": message_id,
        "X-MedGuard-Time": str(sent_at),
        "X-MedGuard-Sequence": str(sequence),
        "X-MedGuard-Signature": signature(key, sender, message_id, sent_at, sequence, resource),
    }, resource


def record(outcome: str, sender: str | None, now: int) -> None:
    transmission = Transmission(sender=sender, received_at=now, outcome=outcome)
    db.session.add(transmission)
    if outcome != "verified":
        db.session.flush()
        db.session.add(IntegrityEvent(transmission_id=transmission.id, reason=outcome, recorded_at=now))
    db.session.commit()
    current_app.logger.info("telemetry outcome=%s sender=%s", outcome, sender or "unidentified")


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return fields


def fhir_response(body: dict, status: int) -> Response:
    return current_app.response_class(
        json.dumps(body), status=status, mimetype="application/fhir+json"
    )


@telemetry.post(ENDPOINT)
def receive() -> Response:
    now = int(time())
    sender = request.headers.get("X-MedGuard-Sender", "")
    message_id = request.headers.get("X-MedGuard-ID", "")
    supplied = request.headers.get("X-MedGuard-Signature", "")
    verified_sender = None

    try:
        sent_at = int(request.headers.get("X-MedGuard-Time", ""))
        sequence = int(request.headers.get("X-MedGuard-Sequence", ""))
        if (
            sender not in MONITORS or str(UUID(message_id)) != message_id
            or not 0 < sequence <= 2**63 - 1 or not 0 <= sent_at <= 253402300799
            or request.mimetype != "application/fhir+json"
        ):
            raise ValueError("Invalid laboratory envelope")
        resource = json.loads(request.get_data().decode("utf-8"), object_pairs_hook=unique_fields)
        expected = signature(current_app.config["HMAC_KEY"], sender, message_id, sent_at, sequence, resource)
        if not hmac.compare_digest(expected.encode(), supplied.encode()):
            outcome, status, issue = "signature", 401, "security"
        else:
            verified_sender = sender
            value = resource["valueQuantity"]["value"]
            if type(value) is not int or not 1 <= value <= 300 or resource != observation(sender, value, sent_at):
                raise ValueError("Invalid synthetic observation")
            if abs(now - sent_at) > FRESHNESS_SECONDS:
                outcome, status, issue = "stale", 422, "expired"
            else:
                # Serialize sequence check and insertion across receiver workers in SQLite.
                db.session.rollback()
                db.session.execute(text("BEGIN IMMEDIATE"))
                previous = db.session.scalar(
                    db.select(func.max(VerifiedObservation.sequence)).filter_by(sender=sender)
                )
                if db.session.get(VerifiedObservation, message_id) or (previous is not None and sequence <= previous):
                    outcome, status, issue = "replay", 409, "conflict"
                else:
                    db.session.add(VerifiedObservation(
                        message_id=message_id, sender=sender, sequence=sequence, sent_at=sent_at, resource=resource,
                    ))
                    record("verified", sender, now)
                    response = fhir_response({**resource, "id": message_id}, 201)
                    response.headers["Location"] = url_for("telemetry.read_observation", message_id=message_id)
                    return response
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        outcome, status, issue = "invalid", 400, "invalid"

    except RequestEntityTooLarge:
        outcome, status, issue = "invalid", 413, "too-costly"

    record(outcome, verified_sender, now)
    return fhir_response({
        "resourceType": "OperationOutcome",
        "issue": [{"severity": "error", "code": issue, "diagnostics": OUTCOMES[outcome]}],
    }, status)


@telemetry.get(f"{ENDPOINT}/<uuid:message_id>")
def read_observation(message_id: UUID) -> Response:
    if g.account is None:
        return fhir_response({"resourceType": "OperationOutcome", "issue": [
            {"severity": "error", "code": "login"},
        ]}, 401)
    stored = db.session.get(VerifiedObservation, str(message_id))
    if stored is None:
        return fhir_response({"resourceType": "OperationOutcome", "issue": [
            {"severity": "error", "code": "not-found"},
        ]}, 404)
    return fhir_response({**stored.resource, "id": stored.message_id}, 200)


def main() -> None:
    parser = argparse.ArgumentParser(description="Send a signed synthetic observation to the local lab.")
    parser.add_argument("--monitor", choices=MONITORS, default="SIM-MON-01")
    parser.add_argument("--heart-rate", type=int, choices=range(1, 301), metavar="1–300", default=72)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    load_dotenv(dotenv_path=".env")
    key = os.environ.get("MEDGUARD_HMAC_KEY", "")
    if len(key) < 32:
        parser.error("Set MEDGUARD_HMAC_KEY to the lab key.")
    headers, resource = signed_headers(key, args.monitor, args.heart_rate)
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535.")
    connection = HTTPConnection("127.0.0.1", args.port, timeout=5)
    try:
        connection.request("POST", ENDPOINT, body=json.dumps(resource).encode(), headers=headers)
        with connection.getresponse() as response:
            if response.status != 201:
                parser.exit(1, f"Receiver returned HTTP {response.status}.\n")
            print(f"HTTP {response.status} · {args.monitor} · {headers['X-MedGuard-ID']}")
    except (OSError, HTTPException):
        parser.exit(1, "Could not reach the local receiver.\n")
    finally:
        connection.close()



if __name__ == "__main__":
    main()
