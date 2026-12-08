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
from .models import DatasetReplay, LoginSession, SimulationRun, VirtualDevice, db
from .secondary import current_row, reference, rows_for
from .navigation import LAB
from .safeguards import audit, command
from .simulator import begin_write, synthetic_values
from .telemetry import CODE_KEYS, ENDPOINT, ingest, panel_request, reading_values, source_from_fhir
from .transmission import FRESHNESS_SECONDS, Exchange, OUTCOMES, record

tamper = Blueprint("tamper", __name__)


def prepare(device, protocol, scenario, *, seed=None, sample_index=0):
    now, sequence = int(time()), time_ns()
    signals, trusted = [], []
    replay = db.session.get(DatasetReplay, device.code)
    if not replay and current_app.config["RESEARCH_MODE"]:
        raise ValueError("Assign a secondary dataset to this monitor first.")
    for index in range(2 if scenario == "reorder" else 1):
        identifier = str(uuid4())
        row = None
        if replay:
            row = current_row(replay)
            metric = {"heart-rate": "heart_rate", "spo2": "spo2"}.get(scenario)
            if (seed is not None or index) or (metric and metric not in row.values):
                eligible = [item for item in db.session.scalars(rows_for(replay, replay.first_row))
                            if metric is None or metric in item.values]
                if not eligible:
                    raise ValueError("No source row contains the requested reading.")
                row = eligible[((seed or 0) + index) % len(eligible)]
        source = reference(row) if row else None
        readings = row.values if row else synthetic_values(device.seed if seed is None else seed, sample_index + index)
        signals.append(make_signal(protocol, device, readings, now, sequence + index, identifier, source))
        trusted.append({"device": device.code, "patient": device.patient_code, "values": readings,
                        "timestamp": now, "sequence": sequence + index, "message_id": identifier, "source": source})
    return signals, trusted


def make_signal(protocol, device, values, stamp, sequence, identifier, source):
    key = current_app.config["HMAC_KEY"]
    if protocol == "FHIR":
        headers, resource = panel_request(key, device.code, device.patient_code, values, stamp, sequence,
                                          identifier, source=source)
        return {"headers": headers, "body": json.dumps(resource)}
    payload = encode_oru(key, device.code, device.patient_code, values, stamp, sequence, identifier, source=source)
    return {"body": payload.decode("ascii")}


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
            if "extension" in resource:
                preview["source"] = source_from_fhir(resource)
            preview["patient"] = resource["subject"]["reference"].removeprefix("Patient/")
            preview["device reference"] = resource["device"]["reference"]
        except (ValueError, KeyError, TypeError):
            preview["payload"] = signal["body"]
    else:
        rows = [row.split("|") for row in signal["body"].split("\r")]
        preview = {}
        actual = None
        expected = original["body"].split("\r")[-2].split("|")[-1]
        if len(rows) >= 6 and rows[0][0] == "MSH" and rows[-2][0] == "ZMG":
            preview.update({"device": rows[0][2], "patient": rows[1][3].split("^")[0],
                            "timestamp": rows[-2][3], "message_id": rows[-2][2], "sequence": rows[-2][4]})
            preview["values"] = {CODE_KEYS[row[3].split("^")[0]]: float(row[5])
                                 for row in rows[3:-2] if row[0] == "OBX"}
            if rows[-3][0] == "ZDS":
                preview["source"] = {"checksum": rows[-3][1], "row": int(rows[-3][2]), "offset": float(rows[-3][3])}
            actual = rows[-2][-1]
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
            if original["source"]:
                from .secondary import verified_source
                exchange.source_row_id = verified_source(device.code, original["source"], original["values"])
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
        if current_app.config["RESEARCH_MODE"] and not db.session.get(DatasetReplay, monitor):
            abort(400)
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
    if current_app.config["RESEARCH_MODE"]:
        devices = [device for device in devices if db.session.get(DatasetReplay, device.code)]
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
