import json
import subprocess
import sys
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns, time, time_ns
from uuid import uuid4

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, session, url_for

from .auth import check_csrf, digest, require_account
from .fixture_gateway import SCENARIOS
from .mllp import ACK_CODES, encode_oru, inspect_message
from .models import LoginSession, SimulationRun, VirtualDevice, db
from .navigation import LAB
from .safeguards import audit, command
from .simulator import begin_write, synthetic_values
from .telemetry import ENDPOINT, ingest, panel_request, reading_values
from .transmission import FRESHNESS_SECONDS, Exchange, OUTCOMES, record

tamper = Blueprint("tamper", __name__)


def prepare(device, protocol, scenario, *, seed=None, sample_index=0):
    now, sequence = int(time()), time_ns()
    signals, trusted = [], []
    for index in range(2 if scenario == "reorder" else 1):
        identifier = str(uuid4())
        readings = synthetic_values(device.seed if seed is None else seed, sample_index + index)
        if protocol == "FHIR":
            headers, resource = panel_request(current_app.config["HMAC_KEY"], device.code, device.patient_code,
                                              readings, now, sequence + index, identifier)
            signal = {"headers": headers, "body": json.dumps(resource)}
        else:
            payload = encode_oru(current_app.config["HMAC_KEY"], device.code, device.patient_code, readings,
                                 now, sequence + index, identifier)
            signal = {"body": payload.decode("ascii")}
        signals.append(signal)
        trusted.append({"device": device.code, "patient": device.patient_code, "values": readings,
                        "timestamp": now, "sequence": sequence + index, "message_id": identifier})
    return signals, trusted


def run_gateway(protocol, scenario, signals):
    fixture = json.dumps({"protocol": protocol, "scenario": scenario, "signals": signals})
    if current_app.config.get("CONTAINER_GATEWAY"):
        connection = HTTPConnection("tamper-gateway", 8090, timeout=5)
        try:
            connection.request("POST", "/fixtures", fixture, {"Content-Type": "application/json"})
            with connection.getresponse() as response:
                if response.status != 200:
                    raise ValueError("The internal gateway rejected the fixture.")
                body = response.read(65537)
                if len(body) > 65536:
                    raise ValueError("The internal gateway response is too large.")
                return json.loads(body)
        except HTTPException as error:
            raise ValueError("The internal gateway returned an unusable response.") from error
        finally:
            connection.close()
    # The isolated interpreter receives only signed synthetic fixtures through stdin.
    # The gateway ships no app imports and does not inherit the application's environment.
    script = Path(__file__).with_name("fixture_gateway.py").resolve()
    with TemporaryDirectory(prefix="medguard-fixture-") as directory:
        result = subprocess.run(
            [sys.executable, "-I", "-S", str(script)], cwd=directory, env={},
            input=fixture,
            text=True, capture_output=True, check=True, timeout=5,
        )
    return json.loads(result.stdout)


def view_signal(protocol, signal, original):
    if protocol == "FHIR":
        headers = signal["headers"]
        actual = headers.get("X-MedGuard-Signature")
        expected = original["headers"]["X-MedGuard-Signature"]
        preview = {"device": headers.get("X-MedGuard-Sender"), "timestamp": headers.get("X-MedGuard-Time"),
                   "message_id": headers.get("X-MedGuard-ID"), "sequence": headers.get("X-MedGuard-Sequence")}
        try:
            resource = json.loads(signal["body"])
            preview["values"] = reading_values(resource)
            preview["patient"] = resource["subject"]["reference"].removeprefix("Patient/")
            preview["device reference"] = resource["device"]["reference"]
        except (ValueError, KeyError, TypeError):
            preview["payload"] = signal["body"]
    else:
        rows = [row.split("|") for row in signal["body"].split("\r")]
        preview = {}
        actual = None
        expected = original["body"].split("\r")[-2].split("|")[-1]
        if len(rows) == 11:
            preview.update({"device": rows[0][2], "patient": rows[1][3].split("^")[0],
                            "timestamp": rows[9][3], "message_id": rows[9][2], "sequence": rows[9][4]})
            preview["values"] = {
                metric: float(row[5]) if "." in row[5] else int(row[5])
                for metric, row in zip(
                    ("heart_rate", "spo2", "systolic", "diastolic", "temperature", "respiratory_rate"),
                    rows[3:9], strict=True,
                )
            }
            actual = rows[9][-1]
        else:
            preview["payload"] = signal["body"]
            preview["HMAC"] = "Unavailable in malformed payload"
            return preview
    preview["HMAC"] = "Absent" if not actual else "Original tag" if actual == expected else "Replaced tag"
    return preview


def fixture_result(protocol, signal, signed, original):
    transmitted = view_signal(protocol, signal, signed)
    changes = [
        key for key, value in original["values"].items()
        if key in transmitted.get("values", {}) and value != transmitted["values"][key]
    ]
    for key in ("device", "patient", "timestamp", "sequence", "message_id"):
        if key in transmitted and str(original[key]) != str(transmitted[key]):
            changes.append(key)
    if transmitted.get("HMAC") in {"Absent", "Replaced tag"}:
        changes.append("HMAC")
    result = {"original": original, "transmitted": transmitted, "received": None, "outcome": "dropped",
              "action": "Gateway discarded the fixture. No receiver decision was made.", "response": None,
              "changes": changes}
    return result


def run_fixture(run, device):
    signals, trusted = prepare(device, run.protocol, run.scenario)
    output = run_gateway(run.protocol, run.scenario, signals)
    attempts = []
    for index, signal in output:
        original = trusted[index]
        result = fixture_result(run.protocol, signal, signals[index], original)
        if run.scenario != "drop":
            now = int(time())
            verification_clock = original["timestamp"] + FRESHNESS_SECONDS + 1 if run.scenario == "delay" else now
            destination = ENDPOINT if run.protocol == "FHIR" else "HL7 v2 fixture receiver"
            exchange = Exchange(run.protocol, "Controlled fixture", "Controlled fixture gateway", destination,
                                perf_counter_ns(), simulation_id=run.id)
            body = signal["body"].encode("ascii")
            if run.protocol == "FHIR":
                outcome, code, _, _ = ingest(signal["headers"], body, now, exchange, verification_time=verification_clock)
                response = f"HTTP {code}"
            else:
                outcome, sender, wire_id = inspect_message(body, exchange, verification_clock)
                response = f"ACK {ACK_CODES[outcome]}"
                record(exchange, outcome, sender, now, f"{response} · {wire_id}")
            result.update(received=view_signal(run.protocol, signal, signals[index]), outcome=outcome,
                          action="Accepted and stored the verified observation." if outcome == "verified" else
                          "Rejected. The last accepted observation was retained.", response=response)
            if run.scenario == "delay":
                result["simulated_age"] = FRESHNESS_SECONDS + 1
        attempts.append(result)
    return attempts


@tamper.route("/tamper-lab", methods=["GET", "POST"])
@require_account(*LAB)
def lab():
    if request.method == "POST":
        check_csrf()
        monitor = request.form.get("monitor", "")
        protocol = request.form.get("protocol")
        scenario = request.form.get("scenario")
        if protocol not in {"FHIR", "HL7"} or scenario not in SCENARIOS or request.form.get("confirm") != "yes":
            abort(400)
        begin_write()
        token_digest = digest(session["login"])
        login = db.session.get(LoginSession, token_digest)
        if not login or login.expires_at <= int(time()):
            abort(401)
        receipt, repeated = command(token_digest, "tamper", {
            "monitor": monitor, "protocol": protocol, "scenario": scenario,
        })
        if repeated:
            return redirect(url_for("tamper.result", run_id=receipt.result_id), code=303)
        device = db.session.get(VirtualDevice, monitor)
        if not device or device.archived:
            abort(404)
        run = SimulationRun(operator_id=g.account.id, device_code=monitor, protocol=protocol,
                            scenario=scenario, created_at=int(time()), attempts=[])
        db.session.add(run)
        db.session.flush()
        try:
            run.attempts = run_fixture(run, device)
        except (subprocess.SubprocessError, ValueError, OSError):
            db.session.rollback()
            current_app.logger.error("fixture gateway outcome=failed")
            abort(503)
        audit("lab.simulation_completed", g.account.id, run.created_at, run_id=run.id,
              monitor=monitor, protocol=protocol, scenario=scenario)
        receipt.result_id = run.id
        db.session.add(receipt)
        db.session.commit()
        return redirect(url_for("tamper.result", run_id=run.id), code=303)

    devices = db.session.scalars(db.select(VirtualDevice).filter_by(archived=False).order_by(VirtualDevice.code)).all()
    recent = db.session.scalars(db.select(SimulationRun).order_by(SimulationRun.id.desc()).limit(12)).all()
    return render_template("tamper.html", devices=devices, scenarios=SCENARIOS, recent=recent, command_id=str(uuid4()))


@tamper.get("/tamper-lab/<int:run_id>")
@require_account(*LAB)
def result(run_id):
    run = db.get_or_404(SimulationRun, run_id)
    return render_template("tamper_result.html", run=run, title=SCENARIOS[run.scenario],
                           outcomes={**OUTCOMES, "dropped": "Dropped before delivery"})


@tamper.get("/modules/tamper")
@require_account(*LAB)
def legacy_lab():
    return redirect(url_for("tamper.lab"))
