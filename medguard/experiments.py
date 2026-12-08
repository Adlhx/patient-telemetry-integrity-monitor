import json
import random
from contextlib import ExitStack, contextmanager
from http.client import HTTPConnection, HTTPException
from subprocess import SubprocessError
from threading import Thread
from time import perf_counter_ns, time
from types import SimpleNamespace
from uuid import uuid4

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, session, url_for
from werkzeug.serving import make_server

from .auth import check_csrf, digest, require_account
from .fixture_gateway import SCENARIOS
from .mllp import Receiver, exchange_ack, parse_ack
from .models import DatasetReplay, Experiment, LoginSession, SimulationRun, Transmission, VirtualDevice, db
from .navigation import LAB, SECURITY
from .safeguards import audit, command
from .secondary import verified_source
from .simulator import begin_write
from .tamper import fixture_result, prepare, run_gateway
from .telemetry import ENDPOINT
from .transmission import FRESHNESS_SECONDS

experiments = Blueprint("experiments", __name__)
READERS = tuple(dict.fromkeys((*SECURITY, *LAB)))
PROTOCOLS = {"HL7": "HL7 v2 / MLLP", "FHIR": "FHIR R4"}
MODIFIED = {"heart-rate", "spo2", "device", "timestamp", "corrupt", "missing-hmac", "invalid-hmac"}


@contextmanager
def serve(server):
    with server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            worker.join()


def fhir_round_trip(port, signal):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("POST", ENDPOINT, body=signal["body"].encode("ascii"), headers=signal["headers"])
        with connection.getresponse() as response:
            body = json.loads(response.read())
            if (response.status == 201 and body.get("resourceType") == "Observation"
                    and body.get("id") == signal["headers"]["X-MedGuard-ID"]):
                return "HTTP 201"
            if response.status in {400, 401, 409, 413, 422} and body.get("resourceType") == "OperationOutcome":
                return f"HTTP {response.status}"
            raise ValueError("Unexpected FHIR response")
    finally:
        connection.close()


def expected(scenario, ordinal):
    if scenario in {"replay", "reorder"}:
        return "legitimate" if ordinal == 1 else "replay"
    if scenario == "normal":
        return "legitimate"
    return "altered" if scenario in MODIFIED else scenario


def deliveries(run, device, sample, ports, fixture):
    signed, originals = prepare(device, run.protocol, run.scenario, seed=sample)
    instructions = run_gateway(run.protocol, run.scenario, signed)
    results = []
    for ordinal, (index, signal) in enumerate(instructions, 1):
        original = originals[index]
        result = fixture_result(run.protocol, signal, signed[index], original)
        result.update(ordinal=ordinal, expected=expected(run.scenario, ordinal), transport="dropped",
                      verification_us=None, end_to_end_us=None, transmission_id=None)
        if run.scenario == "drop":
            results.append(result)
            continue
        fixture.clear()
        fixture.update(run_id=run.id, attempt=ordinal)
        if original["source"]:
            fixture["source_row_id"] = verified_source(device.code, original["source"], original["values"])
        if run.scenario == "delay":
            fixture["verification_time"] = original["timestamp"] + FRESHNESS_SECONDS + 1
            result["simulated_age"] = FRESHNESS_SECONDS + 1
        started = perf_counter_ns()
        try:
            port = ports[run.protocol]
            if run.protocol == "FHIR":
                response = fhir_round_trip(port, signal)
            else:
                ack = exchange_ack(signal["body"].encode("ascii"), port)
                code, _ = parse_ack(ack, original["message_id"], allow_unknown=run.scenario == "corrupt")
                response = f"ACK {code}"
            result.update(response=response, transport="acknowledged", end_to_end_us=(perf_counter_ns() - started) // 1000)
        except (OSError, HTTPException, ValueError):
            result.update(outcome="transport_failure", transport="failed",
                          action="The sender did not receive a usable response.")
        record = db.session.scalar(db.select(Transmission).filter_by(simulation_id=run.id, fixture_attempt=ordinal))
        if record:
            result.update(transmission_id=record.id, verification_us=record.processing_us,
                          received=result["transmitted"], outcome=record.outcome,
                          action="Receiver accepted the observation." if record.outcome == "verified" else
                          "Receiver rejected the observation.")
        elif result["transport"] == "acknowledged":
            result.update(transport="failed", outcome="transport_failure",
                          action="The response could not be matched to a recorded receiver decision.")
        results.append(result)
        if result["transport"] == "failed":
            break
    return results


def run_experiment(experiment_id, device):
    app = current_app._get_current_object()
    experiment = db.session.get(Experiment, experiment_id)
    operator = experiment.operator_id
    rng = random.Random(experiment.seed)
    protocols, scenarios, iterations = experiment.protocols, experiment.scenarios, experiment.iterations
    db.session.commit()
    fixture = {}

    def lab_wsgi(environ, start_response):
        environ["medguard.experiment"] = dict(fixture)
        return app.wsgi_app(environ, start_response)

    final_status = "completed"
    try:
        with ExitStack() as stack:
            ports = {}
            if "HL7" in protocols:
                ports["HL7"] = stack.enter_context(serve(Receiver(app, "127.0.0.1", 0, fixture)))
            if "FHIR" in protocols:
                ports["FHIR"] = stack.enter_context(serve(make_server("127.0.0.1", 0, lab_wsgi)))
            for iteration in range(1, iterations + 1):
                for scenario in scenarios:
                    sample = rng.randrange(2**31)
                    for protocol in protocols:
                        run = SimulationRun(operator_id=operator, device_code=device.code, protocol=protocol,
                                            scenario=scenario, created_at=int(time()), attempts=[],
                                            experiment_id=experiment_id, iteration=iteration)
                        db.session.add(run)
                        db.session.flush()
                        db.session.commit()
                        run.attempts = deliveries(run, device, sample, ports, fixture)
                        db.session.commit()
                        if any(result["transport"] == "failed" for result in run.attempts):
                            raise OSError("An experiment delivery could not be confirmed.")
    except (OSError, SubprocessError, ValueError):
        db.session.rollback()
        current_app.logger.error("Experiment %s interrupted before all planned deliveries.", experiment_id)
        final_status = "interrupted"
    experiment = db.session.get(Experiment, experiment_id)
    experiment.status, experiment.finished_at = final_status, int(time())
    audit(f"lab.experiment_{final_status}", operator, experiment.finished_at, experiment_id=experiment_id)
    db.session.commit()


def experiment_attempts(experiment_id=None):
    query = db.select(SimulationRun).where(SimulationRun.experiment_id.is_not(None))
    if experiment_id is not None:
        query = query.where(SimulationRun.experiment_id == experiment_id)
    return [(run, result) for run in db.session.scalars(query.order_by(SimulationRun.id))
            for result in run.attempts]


def mean_ms(values):
    return round(sum(values) / (1000 * len(values)), 3) if values else None


def metrics(results):
    outcomes = [result for _, result in results]
    altered = [row for row in outcomes if row["expected"] == "altered" and row["received"] is not None]
    legitimate = [row for row in outcomes if row["expected"] == "legitimate" and row["received"] is not None]
    detected = sum(row["outcome"] in {"signature", "invalid", "credentials"} for row in altered)
    false_rejections = sum(row["outcome"] != "verified" for row in legitimate)
    return {
        "attempts": len(outcomes), "transmissions": sum(item["transport"] != "dropped" for item in outcomes),
        "accepted_legitimate": len(legitimate) - false_rejections, "detected": detected,
        "missed": sum(row["outcome"] == "verified" for row in altered), "false_rejections": false_rejections,
        "replay_detections": sum(row["expected"] == "replay" and row["outcome"] == "replay" for row in outcomes),
        "dropped": sum(row["transport"] == "dropped" for row in outcomes),
        "transport_failures": sum(row["transport"] == "failed" for row in outcomes),
        "detection_rate": round(100 * detected / len(altered), 2) if altered else None,
        "false_rejection_rate": round(100 * false_rejections / len(legitimate), 2) if legitimate else None,
        "verification_ms": mean_ms([row["verification_us"] for row in outcomes if row["verification_us"] is not None]),
        "round_trip_ms": mean_ms([row["end_to_end_us"] for row in outcomes if row["end_to_end_us"] is not None]),
    }


@experiments.route("/experiments", methods=["GET", "POST"])
@require_account(*READERS)
def index():
    if request.method == "POST":
        if g.account.role not in LAB:
            abort(403)
        check_csrf()
        iterations, seed = request.form.get("iterations", type=int), request.form.get("seed", type=int)
        requested_protocols, requested_scenarios = set(request.form.getlist("protocol")), set(request.form.getlist("scenario"))
        if (iterations is None or not 1 <= iterations <= 10 or seed is None or not 0 <= seed < 2**31
                or not requested_protocols or not requested_protocols <= PROTOCOLS.keys()
                or not requested_scenarios or not requested_scenarios <= SCENARIOS.keys()):
            abort(400)
        begin_write()
        now = int(time())
        token = digest(session["login"])
        login = db.session.get(LoginSession, token)
        if not login or login.expires_at <= now:
            abort(401)
        device = db.session.get(VirtualDevice, request.form.get("device", ""))
        if not device or device.archived:
            abort(404)
        if current_app.config["RESEARCH_MODE"] and not db.session.get(DatasetReplay, device.code):
            abort(400)
        protocol = [code for code in PROTOCOLS if code in requested_protocols]
        scenarios = [code for code in SCENARIOS if code in requested_scenarios]
        receipt, duplicate = command(token, "experiment", {
            "iterations": iterations, "seed": seed, "device": device.code, "protocol": protocol, "scenarios": scenarios,
        })
        if duplicate:
            return redirect(url_for("experiments.detail", experiment_id=receipt.result_id), code=303)
        fixture_device = SimpleNamespace(code=device.code, patient_code=device.patient_code)
        experiment = Experiment(operator_id=g.account.id, device_code=device.code, seed=seed, iterations=iterations,
                                protocols=protocol, scenarios=scenarios,
                                configuration={"patient": device.patient_code, "freshness_seconds": FRESHNESS_SECONDS,
                                               "transport": "Dedicated IPv4 loopback listeners"},
                                status="running", started_at=now)
        db.session.add(experiment)
        db.session.flush()
        experiment_id = experiment.id
        receipt.result_id = experiment_id
        db.session.add(receipt)
        audit("lab.experiment_started", g.account.id, now, experiment_id=experiment_id)
        db.session.commit()
        run_experiment(experiment_id, fixture_device)
        return redirect(url_for("experiments.detail", experiment_id=experiment_id), code=303)
    runs = db.session.scalars(db.select(Experiment).order_by(Experiment.id.desc()).limit(30)).all()
    devices = db.session.scalars(db.select(VirtualDevice).filter_by(archived=False).order_by(VirtualDevice.code)).all()
    if current_app.config["RESEARCH_MODE"]:
        devices = [device for device in devices if db.session.get(DatasetReplay, device.code)]
    return render_template("experiments.html", runs=runs, devices=devices, protocols=PROTOCOLS, scenarios=SCENARIOS,
                           can_run=g.account.role in LAB, command_id=str(uuid4()))


@experiments.get("/experiments/<int:experiment_id>")
@require_account(*READERS)
def detail(experiment_id):
    experiment = db.get_or_404(Experiment, experiment_id)
    rows = experiment_attempts(experiment_id)
    return render_template("experiment_detail.html", experiment=experiment, rows=rows, totals=metrics(rows),
                           comparison={code: metrics([row for row in rows if row[0].protocol == code])
                                       for code in experiment.protocols}, scenarios=SCENARIOS, protocols=PROTOCOLS)
