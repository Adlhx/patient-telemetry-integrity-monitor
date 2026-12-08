import argparse
import hashlib
import hmac
import json
import os
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException
from time import perf_counter_ns, time, time_ns
from uuid import UUID, uuid4

from dotenv import load_dotenv
from flask import Blueprint, Response, abort, current_app, g, request, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from .catalogue import MONITORS
from .models import DatasetReplay, VerifiedObservation, VirtualDevice, db
from .secondary import SOURCE_URL, verified_source
from .simulator import METRICS, begin_write
from .transmission import Exchange, OUTCOMES, accept, device_key, metadata, record, registered_device

telemetry = Blueprint("telemetry", __name__)
ENDPOINT = "/fhir/r4/Observation"
CODES = {
    "heart_rate": ("8867-4", "/min"),
    "spo2": ("59408-5", "%"),
    "systolic": ("8480-6", "mm[Hg]"),
    "diastolic": ("8462-4", "mm[Hg]"),
    "temperature": ("8310-5", "Cel"),
    "respiratory_rate": ("9279-1", "/min"),
}
SECONDARY_CODES = {**CODES, "pulse_rate": ("8889-8", "/min")}
CODE_KEYS = {code: key for key, (code, _) in SECONDARY_CODES.items()}
PANEL_SYSTEM = "urn:medguard:synthetic-vitals"
FHIR_RESULTS = {
    "verified": (201, ""), "invalid": (400, "invalid"), "signature": (401, "security"),
    "credentials": (401, "security"), "stale": (422, "expired"), "replay": (409, "conflict"),
}


def observation(sender: str, value: int, sent_at: int, patient: str | None = None) -> dict:
    patient_code = patient or MONITORS[sender][1]
    return {
        "resourceType": "Observation",
        "status": "final",
        "category": [{"coding": [{
            "system": "http://terminology.hl7.org/CodeSystem/observation-category",
            "code": "vital-signs",
        }]}],
        "code": {"coding": [{"system": "http://loinc.org", "code": "8867-4", "display": "Heart rate"}]},
        "subject": {"reference": f"Patient/{patient_code}"},
        "device": {"reference": f"Device/{sender}"},
        "effectiveDateTime": datetime.fromtimestamp(sent_at, UTC).isoformat(),
        "valueQuantity": {"value": value, "unit": "beats/minute", "system": "http://unitsofmeasure.org", "code": "/min"},
    }



def panel(sender: str, patient: str, values: dict, sent_at: int) -> dict:
    resource = observation(sender, 0, sent_at, patient)
    resource.pop("valueQuantity")
    # This is a laboratory component profile represented as an R4 Observation.
    system = PANEL_SYSTEM
    resource["code"] = {"coding": [{"system": system, "code": "synthetic-vitals"}]}
    resource["component"] = [
        {"code": {"coding": [{"system": system, "code": key}]},
         "valueQuantity": {"value": values[key], "unit": unit}}
        for key, (_, unit, *_limits) in METRICS.items()
    ]
    return resource


def standard_panel(sender: str, patient: str, values: dict, sent_at: int) -> dict:
    resource = panel(sender, patient, values, sent_at)
    for component, (key, (code, unit_code)) in zip(resource["component"], CODES.items(), strict=True):
        component["code"] = {"coding": [{"system": "http://loinc.org", "code": code,
                                         "display": METRICS[key][0]}]}
        component["valueQuantity"].update({"system": "http://unitsofmeasure.org", "code": unit_code})
    return resource


def secondary_panel(sender, patient, values, stamp, source):
    content = observation(sender, 0, stamp, patient)
    content.pop("valueQuantity")
    content["code"] = {"coding": [{"system": PANEL_SYSTEM, "code": "bidmc-numerics"}]}
    content["component"] = [
        {"code": {"coding": [{"system": "http://loinc.org", "code": code}]},
         "valueQuantity": {"value": values[key], "system": "http://unitsofmeasure.org", "code": unit}}
        for key, (code, unit) in SECONDARY_CODES.items() if key in values
    ]
    content["extension"] = [{"url": SOURCE_URL, "extension": [
        {"url": "checksum", "valueString": source["checksum"]},
        {"url": "row", "valueInteger": source["row"]},
        {"url": "offsetSeconds", "valueDecimal": source["offset"]},
    ]}]
    return content


def source_from_fhir(content):
    extensions = content["extension"][0]["extension"]
    return {"checksum": extensions[0]["valueString"], "row": extensions[1]["valueInteger"],
            "offset": extensions[2]["valueDecimal"]}


def permits_legacy(sender):
    return not current_app.config["RESEARCH_MODE"] and db.session.get(DatasetReplay, sender) is None


def reading_values(resource: dict) -> dict:
    if "valueQuantity" in resource:
        return {"heart_rate": resource["valueQuantity"]["value"]}
    values = {}
    for component in resource["component"]:
        code = component["code"]["coding"][0]["code"]
        values[CODE_KEYS.get(code, code)] = component["valueQuantity"]["value"]
    return values


def valid_values(values: dict) -> bool:
    return set(values) == set(METRICS) and all(
        type(values[key]) in (float, int) and low <= values[key] * scale <= high
        for key, (_, _, low, high, scale) in METRICS.items()
    )


def signature(key: str, sender: str, message_id: str, sent_at: int, sequence: int, resource: dict, version: str = "1") -> str:
    payload = {
        "protocol": f"medguard-fhir-r4-v{version}",
        "sender": sender,
        "message_id": message_id,
        "sent_at": sent_at,
        "sequence": sequence,
        "observation": resource,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    secret = device_key(key, sender) if version == "2" else key.encode("utf-8")
    return hmac.new(secret, canonical.encode("utf-8"), hashlib.sha256).hexdigest()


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


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return fields


def fhir_response(body: dict, status: int) -> Response:
    return current_app.response_class(
        json.dumps(body), status=status, mimetype="application/fhir+json"
    )


def ingest(headers, raw: bytes, now: int, exchange: Exchange, *, verification_time: int | None = None):
    """Verify and persist within the caller's SQLite write transaction."""
    sender = headers.get("X-MedGuard-Sender", "")
    exchange.claimed_sender = sender
    supplied = headers.get("X-MedGuard-Signature", "")
    version = headers.get("X-MedGuard-Version", "1")
    authenticated_sender = None
    stored = None
    outcome = "invalid"
    try:
        message_id, sent_at, sequence = metadata(headers.get("X-MedGuard-ID", ""),
                                                 headers.get("X-MedGuard-Time", ""),
                                                 headers.get("X-MedGuard-Sequence", ""))
        exchange.message_id = message_id
        if version not in {"1", "2"}:
            raise ValueError
        resource = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
        expected = signature(current_app.config["HMAC_KEY"], sender, message_id, sent_at, sequence, resource, version)
        device = registered_device(sender)
        if not hmac.compare_digest(expected.encode("ascii"), supplied.encode("utf-8")):
            outcome = "signature"
        elif device is None:
            outcome = "credentials"
        else:
            authenticated_sender = sender
            exchange.sent_at = sent_at
            values = reading_values(resource)
            if "extension" in resource:
                if version != "2":
                    raise ValueError
                source = source_from_fhir(resource)
                exchange.source_row_id = verified_source(sender, source, values)
                template = secondary_panel(sender, device.patient_code, values, sent_at, source)
            elif not permits_legacy(sender):
                raise ValueError
            elif "component" in resource:
                if not valid_values(values):
                    raise ValueError
                template = (standard_panel if version == "2" else panel)(sender, device.patient_code, values, sent_at)
            else:
                value = values["heart_rate"]
                if type(value) is not int or not 1 <= value <= 300:
                    raise ValueError
                template = observation(sender, value, sent_at, device.patient_code)
            if resource != template:
                raise ValueError
            outcome, stored = accept(message_id, sender, sent_at, sequence, resource,
                                     now if verification_time is None else verification_time)
    except (ValueError, TypeError, KeyError, IndexError, RecursionError, OverflowError):
        outcome = "invalid"

    status, issue = FHIR_RESULTS[outcome]
    record(exchange, outcome, authenticated_sender, now, f"HTTP {status} " + (
        "Observation" if stored is not None else "OperationOutcome"
    ))
    return outcome, status, issue, stored


def panel_request(key: str, sender: str, patient: str, values: dict, stamp: int,
                  sequence: int, message_id: str, *, source=None) -> tuple[dict, dict]:
    resource = (secondary_panel(sender, patient, values, stamp, source) if source
                else standard_panel(sender, patient, values, stamp))
    return {
        "Content-Type": "application/fhir+json", "X-MedGuard-Version": "2",
        "X-MedGuard-Sender": sender, "X-MedGuard-ID": message_id,
        "X-MedGuard-Time": str(stamp), "X-MedGuard-Sequence": str(sequence),
        "X-MedGuard-Signature": signature(key, sender, message_id, stamp, sequence, resource, "2"),
    }, resource


def send_panel(device: VirtualDevice, values: dict, now: int) -> str:
    exchange = Exchange("FHIR", "Internal FHIR observation", "Local simulator", ENDPOINT, perf_counter_ns())
    headers, resource = panel_request(current_app.config["HMAC_KEY"], device.code, device.patient_code,
                                      values, now, time_ns(), str(uuid4()))
    outcome, _, _, _ = ingest(headers, json.dumps(resource).encode(), now, exchange)
    return outcome


@telemetry.post(ENDPOINT)
def receive() -> Response:
    now = int(time())
    fixture = request.environ.get("medguard.experiment", {})
    if current_app.config["MANAGEMENT_ONLY"] and not fixture:
        abort(404)
    port = request.environ.get("REMOTE_PORT")
    source = f"{request.remote_addr or 'Local client'}{f':{port}' if port else ''}"
    exchange = Exchange("FHIR", f"POST {ENDPOINT}", source, request.host + ENDPOINT, perf_counter_ns(),
                        claimed_sender=request.headers.get("X-MedGuard-Sender"),
                        simulation_id=fixture.get("run_id"), fixture_attempt=fixture.get("attempt"), source_row_id=fixture.get("source_row_id"))
    try:
        raw = request.get_data()
    except RequestEntityTooLarge:
        outcome, status, issue, stored = "invalid", 413, "too-costly", None
        record(exchange, outcome, None, now, "HTTP 413 OperationOutcome")
    else:
        begin_write()
        if request.mimetype != "application/fhir+json":
            outcome, status, issue, stored = "invalid", 400, "invalid", None
            record(exchange, outcome, None, now, "HTTP 400 OperationOutcome")
        else:
            outcome, status, issue, stored = ingest(
                request.headers, raw, now, exchange, verification_time=fixture.get("verification_time"),
            )
    db.session.commit()
    if stored is not None:
        response = fhir_response({**stored.resource, "id": stored.message_id}, status)
        response.headers["Location"] = url_for("telemetry.read_observation", message_id=stored.message_id)
        return response
    return fhir_response({"resourceType": "OperationOutcome", "issue": [
        {"severity": "error", "code": issue, "diagnostics": OUTCOMES[outcome]},
    ]}, status)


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
    parser.add_argument("--monitor", default="SIM-MON-01")
    parser.add_argument("--heart-rate", type=int, choices=range(1, 301), metavar="1–300", default=72)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--panel", action="store_true", help="Send a reproducible six-vital panel.")
    parser.add_argument("--patient", help="Override the fictional patient assignment for a panel.")
    parser.add_argument("--seed", type=int, default=404)
    parser.add_argument("--index", type=int, default=0)
    args = parser.parse_args()
    load_dotenv(dotenv_path=".env")
    key = os.environ.get("MEDGUARD_HMAC_KEY", "")
    if len(key) < 32:
        parser.error("Set MEDGUARD_HMAC_KEY to the lab key.")
    if args.panel:
        from .simulator import synthetic_values

        patient = args.patient or MONITORS.get(args.monitor, (None, None))[1]
        if patient is None:
            parser.error("Provide --patient for this monitor.")
        headers, resource = panel_request(key, args.monitor, patient, synthetic_values(args.seed, args.index),
                                          int(time()), time_ns(), str(uuid4()))
    else:
        if args.monitor not in MONITORS:
            parser.error("Use a Phase 1 monitor or specify --panel and --patient.")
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
