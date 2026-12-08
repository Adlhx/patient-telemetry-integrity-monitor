from datetime import UTC, datetime
from time import time
from uuid import uuid4

from flask import Blueprint, abort, current_app, jsonify, render_template, request
from sqlalchemy import and_, or_

from .auth import check_csrf, require_account
from .models import (
    Account, ControlLease, DatasetReplay, GeneratedReading, LoginSession, MonitorAccessEvent, SimulationRun, SyntheticPatient,
    Transmission, VerifiedObservation, VirtualDevice, Ward, db,
)
from .monitor_access import (
    CONTROL_SECONDS, active_viewers, event, expire_sessions, heartbeat, live_lease, owns, visitor,
)
from .navigation import AUDIT, LAB
from .safeguards import command, justification
from .secondary import advance, current_row, replay_details
from .secondary_delivery import deliver, prepare_delivery
from .simulator import METRICS, begin_write, generate
from .telemetry import reading_values, send_panel
from .transmission import OUTCOMES

monitors = Blueprint("monitors", __name__)


def find_device(code):
    device = db.session.get(VirtualDevice, code)
    if not device or device.archived:
        abort(404)
    return device


def latest_verified(device):
    query = db.select(VerifiedObservation).where(
        VerifiedObservation.sender == device.code,
        VerifiedObservation.resource["subject"]["reference"].as_string() == f"Patient/{device.patient_code}",
    )
    replay = db.session.get(DatasetReplay, device.code)
    if replay:
        query = query.where(VerifiedObservation.resource["extension"][0]["extension"][0]["valueString"].as_string()
                            == replay.dataset.checksum)
    elif current_app.config["RESEARCH_MODE"]:
        return None
    return db.session.scalar(query.order_by(VerifiedObservation.sequence.desc()).limit(1))


def latest_transmission(device):
    runs = db.select(SimulationRun.id).where(SimulationRun.device_code == device.code)
    return db.session.scalar(db.select(Transmission).where(or_(
        Transmission.sender == device.code, Transmission.simulation_id.in_(runs),
        and_(Transmission.simulation_id.is_(None), Transmission.sender.is_(None),
             Transmission.claimed_sender == device.code),
    )).order_by(Transmission.id.desc()).limit(1))


def rejection_notice(transmission):
    if not transmission or transmission.outcome == "verified":
        return None
    if not transmission.sender and transmission.simulation_id is None:
        return f"Rejected transmission with an unverified sender claim · {OUTCOMES[transmission.outcome]}"
    return f"Latest transmission rejected · {OUTCOMES[transmission.outcome]}"


def current_samples(device, limit):
    return db.session.scalars(db.select(GeneratedReading).filter_by(
        device_code=device.code, run=device.run,
    ).order_by(GeneratedReading.id.desc()).limit(limit)).all()


def activity_rows(query):
    return query.join(Account, MonitorAccessEvent.account_id == Account.id)


def snapshot(device, actor, now):
    replay = db.session.get(DatasetReplay, device.code)
    samples = current_samples(device, 48) if replay or not current_app.config["RESEARCH_MODE"] else []
    verified = latest_verified(device)
    lease = live_lease(device.code, now)
    controller = db.session.get(Account, lease.account_id).username if lease else None
    last_event = latest_transmission(device)
    actions = db.session.execute(activity_rows(
        db.select(MonitorAccessEvent.action, Account.username, MonitorAccessEvent.occurred_at)
        .select_from(MonitorAccessEvent).where(MonitorAccessEvent.device_code == device.code)
    ).order_by(MonitorAccessEvent.id.desc()).limit(10)).all()
    return {
        "state": device.state, "interval": device.interval_seconds,
        "generated": samples[0].values if samples else {},
        "generated_at": samples[0].generated_at if samples else None,
        "verified": reading_values(verified.resource) if verified else {},
        "verified_at": verified.sent_at if verified else None,
        "transmission": OUTCOMES[last_event.outcome] if last_event else "No transmissions",
        "rejection": rejection_notice(last_event),
        "replay": replay_details(replay) if replay else None,
        "research_only": current_app.config["RESEARCH_MODE"],
        "viewers": active_viewers(device.code, now), "controller": controller, "owns_control": owns(lease, actor),
        "actions": [(action.replace("_", " ").capitalize(), user, stamp) for action, user, stamp in actions],
        "history": [[item.generated_at, item.values] for item in reversed(samples)],
    }


@monitors.get("/monitors/<code>")
@require_account()
def detail(code):
    tab_id = str(uuid4())
    actor = visitor(tab_id)
    begin_write()
    now = int(time())
    device = find_device(code)
    event(device, actor.account_id, "view", "page_opened", now)
    db.session.commit()
    patient = db.session.get(SyntheticPatient, device.patient_code)
    ward = db.session.get(Ward, patient.ward_code)
    metrics = {**METRICS, "pulse_rate": ("Pulse rate", "bpm", 0, 0, 1)}
    if current_app.config["RESEARCH_MODE"] or db.session.get(DatasetReplay, code):
        metrics = {key: metric for key, metric in metrics.items() if key in {"heart_rate", "spo2", "respiratory_rate", "pulse_rate"}}
    return render_template("monitor.html", device=device, patient=patient, ward=ward, tab_id=tab_id,
                           state=snapshot(device, actor, now), metrics=metrics, can_control=actor.role in LAB)


@monitors.post("/monitors/<code>/heartbeat")
@require_account()
def pulse(code):
    check_csrf()
    actor = visitor(request.form.get("tab", ""))
    begin_write()
    now = int(time())
    device = find_device(code)
    login = db.session.get(LoginSession, actor.login_digest)
    if not login or login.expires_at <= now:
        abort(401)
    expire_sessions(now)
    heartbeat(device, actor, now, request.form.get("keep_control") == "1")
    db.session.commit()
    return jsonify(snapshot(device, actor, now))


@monitors.post("/monitors/<code>/control")
@require_account(*LAB)
def control(code):
    check_csrf()
    actor = visitor(request.form.get("tab", ""))
    action = request.form.get("action")
    if action not in {"acquire", "release", "revoke", "start", "pause", "stop", "send", "reset", "interval"}:
        abort(400)
    begin_write()
    now = int(time())
    device = find_device(code)
    login = db.session.get(LoginSession, actor.login_digest)
    if not login or login.expires_at <= now:
        abort(401)
    if action == "revoke" and actor.role != "administrator":
        abort(403)
    if action in {"reset", "revoke"} and request.form.get("confirm") != "yes":
        return jsonify(error="Confirm this action before continuing."), 400
    reason = None
    if action == "revoke":
        try:
            reason = justification()
        except ValueError as error:
            return jsonify(error=str(error)), 400
    prepared = None
    receipt, repeated = command(actor.login_digest, f"monitor:{code}", {
        "tab": actor.tab_id, "action": action, "interval": request.form.get("interval"), "reason": reason,
    })
    if repeated:
        return jsonify({**snapshot(device, actor, now), "duplicate": True})
    expire_sessions(now)
    lease = db.session.get(ControlLease, code)

    if action == "revoke":
        if lease:
            event(device, lease.account_id, "control", "control_revoked", now)
            db.session.delete(lease)
            event(device, actor.account_id, "control", "lease_revoked_by_admin", now,
                  {"justification": reason, "affected_user": db.session.get(Account, lease.account_id).username})
    elif action == "acquire" and lease is None:
        db.session.add(ControlLease(device_code=code, login_digest=actor.login_digest, tab_id=actor.tab_id,
                                    account_id=actor.account_id, expires_at=now + CONTROL_SECONDS))
        event(device, actor.account_id, "control", "control_acquired", now)
    elif not owns(lease, actor):
        event(device, actor.account_id, "control", "control_conflict", now)
        db.session.commit()
        return jsonify(error="Monitor control conflict: this tab does not hold the exclusive lease."), 409
    elif action == "release":
        db.session.delete(lease)
        event(device, actor.account_id, "control", "control_released", now)
    else:
        lease.expires_at = now + CONTROL_SECONDS
        replay = db.session.get(DatasetReplay, code)
        if replay and action in {"start", "reset", "pause", "stop", "send", "interval"}:
            if action == "interval":
                return jsonify(error="Change playback speed in Secondary Dataset Management."), 400
            if action in {"start", "reset"} and (device.state != "running" or action == "reset"):
                if device.state == "completed" and action != "reset":
                    return jsonify(error="Dataset playback completed. Choose Restart playback."), 400
                if action == "reset":
                    replay.current_row, replay.replayed = None, 0
                    device.run += 1
                    device.sample_index = 0
                device.state = "running"
                advance(device, replay, time())
            elif action in {"pause", "stop"}:
                device.state, replay.due_at = ("paused" if action == "pause" else "stopped"), None
            elif action == "send":
                row = current_row(replay)
                if row is None:
                    return jsonify(error="No observations available."), 400
                prepared = prepare_delivery(device, replay, row)
            if not prepared:
                event(device, actor.account_id, "control", action, now)
        elif current_app.config["RESEARCH_MODE"] and action in {"start", "send"}:
            return jsonify(error="No dataset assigned."), 400
        elif action == "start" and device.state != "running":
            device.state = "running"
            generate(device, now)
            device.next_sample_at = now + device.interval_seconds
        elif action == "pause" and device.state == "running":
            device.state, device.next_sample_at = "paused", None
        elif action == "stop":
            device.state, device.next_sample_at = "stopped", None
        elif action == "reset":
            device.state, device.next_sample_at = "stopped", None
            device.run += 1
            device.sample_index = 0
        elif action == "send":
            sample = generate(device, now)
            outcome = send_panel(device, sample.values, now)
            event(device, actor.account_id, "control", f"send_{outcome}", now)
        elif action == "interval":
            interval = request.form.get("interval", type=int)
            if interval is None or not 1 <= interval <= 300:
                abort(400)
            previous_interval = device.interval_seconds
            device.interval_seconds = interval
            if device.state == "running":
                device.next_sample_at = now + interval
            event(device, actor.account_id, "configuration", "interval_updated", now,
                  {"before": {"interval": previous_interval}, "after": {"interval": interval}})
        if action not in {"acquire", "send", "interval"}:
            event(device, actor.account_id, "control", action, now)

    db.session.add(receipt)
    db.session.commit()
    if prepared:
        from http.client import HTTPException
        try:
            outcome = deliver(prepared) or "transport_failure"
        except (OSError, ValueError, HTTPException):
            outcome = "transport_failure"
        event(device, actor.account_id, "control", f"send_{outcome}", int(time()))
        db.session.commit()
        if outcome == "transport_failure":
            return jsonify(error="No response from the local receiver."), 503
    return jsonify(snapshot(device, actor, now))


def time_filter(name):
    value = request.args.get(name)
    if value:
        try:
            return int(datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC).timestamp())
        except (ValueError, OverflowError):
            abort(400)
    return None


@monitors.get("/monitor-access")
@require_account(*AUDIT)
def access():
    now = int(time())
    query = activity_rows(db.select(MonitorAccessEvent).select_from(MonitorAccessEvent))
    for field, column in (("ward", MonitorAccessEvent.ward_code), ("device", MonitorAccessEvent.device_code),
                          ("user", Account.username), ("kind", MonitorAccessEvent.kind)):
        if value := request.args.get(field, "").strip():
            query = query.where(column == value)
    since, until = time_filter("since"), time_filter("until")
    if since is not None:
        query = query.where(MonitorAccessEvent.occurred_at >= since)
    if until is not None:
        query = query.where(MonitorAccessEvent.occurred_at < until + 60)
    page = db.paginate(query.order_by(MonitorAccessEvent.id.desc()), per_page=25)
    devices = db.session.scalars(db.select(VirtualDevice).filter_by(archived=False).order_by(VirtualDevice.code))
    live = []
    for device in devices:
        patient = db.session.get(SyntheticPatient, device.patient_code)
        if request.args.get("ward") not in (None, "", patient.ward_code):
            continue
        if request.args.get("device") not in (None, "", device.code):
            continue
        viewers = active_viewers(device.code, now)
        lease = live_lease(device.code, now)
        controller = db.session.get(Account, lease.account_id).username if lease else None
        if user := request.args.get("user"):
            viewers = [name for name in viewers if name == user]
            controller = controller if controller == user else None
        if request.args.get("kind") == "view":
            controller = None
        if request.args.get("kind") == "control":
            viewers = []
        if viewers or controller:
            live.append((device.code, viewers, controller))
    filters = {field: value for field, value in request.args.items()
               if field in {"ward", "device", "user", "kind", "since", "until"}}
    return render_template("monitor_access.html", page=page, live=live, filters=filters)
