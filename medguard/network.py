from time import time

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for
from sqlalchemy import func, or_

from .auth import require_account
from .fixture_gateway import SCENARIOS
from .models import (
    Account, GeneratedReading, MonitorAccessEvent, ServicePulse, SimulationRun, SyntheticPatient,
    Transmission, VerifiedObservation, VirtualDevice, Ward, db,
)
from .monitor_access import active_viewers, live_lease
from .navigation import LAB, SECURITY
from .transmission import OUTCOMES

network = Blueprint("network", __name__)
PROTOCOLS = {"HL7": ("hl7", "HL7 v2 / MLLP"), "FHIR": ("fhir", "FHIR R4")}


def stats(*clauses):
    base = db.select(Transmission).where(*clauses)
    total = db.session.scalar(db.select(func.count(Transmission.id)).where(*clauses))
    latest = db.session.scalar(base.order_by(Transmission.id.desc()).limit(1))
    controlled = db.session.scalar(db.select(func.count(Transmission.id)).where(
        *clauses, Transmission.simulation_id.is_not(None), Transmission.outcome != "verified",
    ))
    return total, latest, controlled


def pulse_status(name, now):
    pulse = db.session.get(ServicePulse, name)
    if pulse is None:
        return "No heartbeat recorded"
    return "Recent heartbeat" if 0 <= now - pulse.observed_at <= 12 else "Heartbeat expired"


def topology(now):
    wards = db.session.scalars(db.select(Ward).order_by(Ward.name)).all()
    devices = db.session.execute(db.select(VirtualDevice, SyntheticPatient.ward_code)
        .join(SyntheticPatient).filter(VirtualDevice.archived.is_(False))
        .order_by(SyntheticPatient.ward_code, VirtualDevice.code)).all()
    height = max(len(wards), len(devices), 3) * 76 + 22
    nodes, edges = {}, []

    def node(key, title, state, column, row=None, count=1, **metadata):
        y = ((height - 52) // 2) if row is None else int((height - 70) * (row + .5) / count) + 8
        nodes[key] = dict(title=title, state=state, x=14 + column * 190, y=y,
                          href=url_for("network.view", node=key, _anchor="network-node"), **metadata)

    def edge(source, target, protocol, info=None, *, label=None, dropped=0):
        count, last, controlled = info or (None, None, 0)
        status = label or ("Deliveries recorded" if count else "No delivery recorded")
        if dropped:
            status = f"{status} · {dropped} dropped"
        edges.append(dict(source=source, target=target, protocol=protocol, count=count, last=last,
                          controlled=controlled, dropped=dropped, status=status,
                          outcome=OUTCOMES[last.outcome] if last else "—"))

    gateway_runs = db.session.scalar(db.select(func.count()).select_from(SimulationRun))
    worker = pulse_status("monitor-worker", now)
    composed = current_app.config["MANAGEMENT_ONLY"]
    node("sender", "Telemetry sender", "Separate Compose service" if composed else "On demand", 2,
         detail=f"Monitor scheduler: {worker}. This view observes sender activity through recorded deliveries.")
    node("gateway", "Controlled tamper gateway", "Runs recorded" if gateway_runs else "No runs recorded", 3,
         detail="Controlled fixture hand-off to protocol verifiers inside the lab application.")
    node("hl7", "HL7 v2 / MLLP receiver", pulse_status("mllp-receiver", now), 4, 0, 2,
         detail="The heartbeat is emitted by the local MLLP listener. Fixture delivery does not use its TCP socket.")
    node("fhir", "FHIR receiver", pulse_status("fhir-receiver", now) if composed else "Flask route available",
         4, 1, 2, detail="Compose records the receiver's internal health heartbeat. The local development app serves FHIR directly.")
    node("verification", "Integrity verification", "Application service", 5,
         detail="Both protocol receivers record their acceptance or rejection here.")
    node("dashboard", "Clinical dashboard", "Verified readings only", 6, 0, 2,
         detail="Synthetic dashboard populated from the accepted observation store.")
    node("security", "Security monitoring server", "Event store available", 6, 1, 2,
         detail="Local monitoring service for transmission outcomes and integrity events.")
    for index, ward in enumerate(wards):
        node(f"ward:{ward.code}", ward.name, "Synthetic ward", 0, index, len(wards), ward=ward)
    for index, (device, ward_code) in enumerate(devices):
        state = device.state.capitalize()
        device_worker = pulse_status(f"monitor-worker-{sum(device.code.encode('ascii')) % 3}", now) if composed else worker
        if device.state == "running" and device_worker != "Recent heartbeat":
            state = "Running · worker unconfirmed"
        key = f"monitor:{device.code}"
        node(key, device.code, state, 1, index, len(devices), device=device)
        edge(f"ward:{ward_code}", key, "Assignment", label="Configured assignment")
        fixture = db.select(SimulationRun.id).where(SimulationRun.device_code == device.code)
        edge(key, "sender", "Lab telemetry", stats(or_(Transmission.sender == device.code,
                                                       Transmission.simulation_id.in_(fixture))))
    fixture_info = stats(Transmission.simulation_id.is_not(None))
    all_dropped = db.session.scalar(db.select(func.count()).select_from(SimulationRun).filter_by(scenario="drop"))
    edge("sender", "gateway", "Lab fixture", fixture_info, dropped=all_dropped)
    for protocol, (service, name) in PROTOCOLS.items():
        dropped = db.session.scalar(db.select(func.count()).select_from(SimulationRun).filter_by(
            protocol=protocol, scenario="drop",
        ))
        edge("gateway", service, f"{name} fixture", stats(Transmission.protocol == protocol,
                                                         Transmission.simulation_id.is_not(None)), dropped=dropped)
        edge("sender", service, name, stats(Transmission.protocol == protocol, Transmission.simulation_id.is_(None)))
        edge(service, "verification", name, stats(Transmission.protocol == protocol))
    edge("verification", "dashboard", "Verified observations", stats(Transmission.outcome == "verified"))
    edge("verification", "security", "Verification events", stats())
    return nodes, edges, height


def node_data(key, node, now):
    fields, history, transmissions, runs, links = [], [], [], [], []
    if device := node.get("device"):
        patient = db.session.get(SyntheticPatient, device.patient_code)
        ward = db.session.get(Ward, patient.ward_code)
        lease = live_lease(device.code, now)
        sample_stamp = db.session.scalar(db.select(func.max(GeneratedReading.generated_at)).filter_by(
            device_code=device.code, run=device.run,
        ))
        fields = [
            ("Ward", ward.name), ("Fictional patient", device.patient_code), ("Interval", f"{device.interval_seconds} s"),
            ("Seed", device.seed), ("Latest generated", sample_stamp),
            ("Active authenticated viewers", ", ".join(active_viewers(device.code, now)) or "None"),
            ("Active controller", db.session.get(Account, lease.account_id).username if lease else "None"),
        ]
        history = db.session.scalars(db.select(MonitorAccessEvent).where(
            MonitorAccessEvent.device_code == device.code, MonitorAccessEvent.kind != "configuration",
        )
            .order_by(MonitorAccessEvent.id.desc()).limit(12)).all()
        configuration = db.session.scalars(db.select(MonitorAccessEvent).filter_by(
            device_code=device.code, kind="configuration",
        ).order_by(MonitorAccessEvent.id.desc()).limit(5)).all()
        links.append(("Open patient monitor", url_for("monitors.detail", code=device.code)))
        fixture_ids = db.select(SimulationRun.id).where(SimulationRun.device_code == device.code)
        events = db.select(Transmission).where(or_(Transmission.sender == device.code,
                                                   Transmission.simulation_id.in_(fixture_ids)))
    else:
        configuration = []
        events = db.select(Transmission)
        if key == "gateway":
            events = events.where(Transmission.simulation_id.is_not(None))
            if g.account.role in LAB:
                links.append(("Open tamper simulation lab", url_for("tamper.lab")))
        if key in {"hl7", "fhir"}:
            events = events.where(Transmission.protocol == key.upper())
        if key == "dashboard":
            events = events.where(Transmission.outcome == "verified")
            fields.append(("Stored observations", db.session.scalar(db.select(func.count()).select_from(VerifiedObservation))))
            links.append(("Open telemetry overview", url_for("views.overview")))
        if ward := node.get("ward"):
            fields.append(("Ward ID", ward.code))
            links.append(("Open virtual hospital", url_for("views.hospital")))
            events = events.join(VirtualDevice, VirtualDevice.code == Transmission.sender).join(SyntheticPatient).where(
                SyntheticPatient.ward_code == ward.code,
            )
    if key in {"gateway", "sender"} or node.get("device"):
        query = db.select(SimulationRun)
        if node.get("device"):
            query = query.filter_by(device_code=node["device"].code)
        runs = db.session.scalars(query.order_by(SimulationRun.id.desc()).limit(6)).all()
    if g.account.role in SECURITY:
        transmissions = db.session.scalars(events.order_by(Transmission.id.desc()).limit(8)).all()
    return fields, history, configuration, transmissions, runs, links


@network.get("/device-network")
@require_account()
def view():
    now = int(time())
    nodes, edges, height = topology(now)
    selected = request.args.get("node", "sender")
    if selected not in nodes:
        abort(404)
    return render_template("network.html", nodes=nodes, edges=edges, height=height,
                           selected=selected, node=nodes[selected], data=node_data(selected, nodes[selected], now), observed_at=now,
                           outcomes=OUTCOMES, scenarios=SCENARIOS, show_lab=g.account.role in LAB)


@network.get("/modules/network")
@require_account()
def legacy_network():
    return redirect(url_for("network.view"))
