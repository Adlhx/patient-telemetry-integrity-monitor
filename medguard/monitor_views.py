from datetime import UTC, datetime
from time import time
from uuid import uuid4

from flask import Blueprint, abort, jsonify, render_template, request

from .auth import check_csrf, require_account
from .models import (
    Account, ControlLease, GeneratedReading, LoginSession, MonitorAccessEvent, SyntheticPatient,
    Transmission, VerifiedObservation, VirtualDevice, Ward, db,
)
from .monitor_access import (
    CONTROL_SECONDS, active_viewers, event, expire_sessions, heartbeat, live_lease, owns, visitor,
)
from .navigation import AUDIT, LAB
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
    return db.session.scalar(db.select(VerifiedObservation).where(
        VerifiedObservation.sender == device.code,
        VerifiedObservation.resource["subject"]["reference"].as_string() == f"Patient/{device.patient_code}",
    ).order_by(VerifiedObservation.sequence.desc()).limit(1))


def current_samples(device, limit):
    return db.session.scalars(db.select(GeneratedReading).filter_by(
        device_code=device.code, run=device.run,
    ).order_by(GeneratedReading.id.desc()).limit(limit)).all()


def activity_rows(query):
    return query.join(Account, MonitorAccessEvent.account_id == Account.id)


def snapshot(device, actor, now):
    samples = current_samples(device, 48)
    verified = latest_verified(device)
    lease = live_lease(device.code, now)
    controller = db.session.get(Account, lease.account_id).username if lease else None
    last_event = db.session.scalar(db.select(Transmission).filter_by(sender=device.code)
                                  .order_by(Transmission.id.desc()).limit(1))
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
    return render_template("monitor.html", device=device, patient=patient, ward=ward, tab_id=tab_id,
                           state=snapshot(device, actor, now), metrics=METRICS, can_control=actor.role in LAB)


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
    expire_sessions(now)
    lease = db.session.get(ControlLease, code)

    if action == "revoke":
        if actor.role != "administrator":
            abort(403)
        if lease:
            event(device, lease.account_id, "control", "control_revoked", now)
            db.session.delete(lease)
            event(device, actor.account_id, "control", "lease_revoked_by_admin", now)
    elif action == "acquire" and lease is None:
        db.session.add(ControlLease(device_code=code, login_digest=actor.login_digest, tab_id=actor.tab_id,
                                    account_id=actor.account_id, expires_at=now + CONTROL_SECONDS))
        event(device, actor.account_id, "control", "control_acquired", now)
    elif not owns(lease, actor):
        event(device, actor.account_id, "control", "control_conflict", now)
        db.session.commit()
        return jsonify(error="This tab does not hold the control lease."), 409
    elif action == "release":
        db.session.delete(lease)
        event(device, actor.account_id, "control", "control_released", now)
    else:
        lease.expires_at = now + CONTROL_SECONDS
        if action == "start" and device.state != "running":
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

    db.session.commit()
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
