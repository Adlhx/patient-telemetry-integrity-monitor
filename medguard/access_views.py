from time import time

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from sqlalchemy import case, literal, or_, union_all
from sqlalchemy.orm import joinedload

from .auth import check_csrf, digest, require_account
from .models import Account, AuditRecord, ControlLease, LoginSession, MonitorAccessEvent, MonitorView, VirtualDevice, db
from .monitor_access import release_login
from .navigation import AUDIT, MANAGEMENT
from .safeguards import audit, justification
from .simulator import begin_write

access = Blueprint("access", __name__)

CATEGORIES = {
    "authentication": "Authentication",
    "denied": "Access denied",
    "monitor": "Monitor access and control",
    "configuration": "Configuration",
    "simulation": "Simulation",
    "administration": "Administration and review",
}


def history_query():
    audit_category = case(
        (AuditRecord.action.in_(("auth.access_denied", "auth.login_denied", "investigation.action_denied")), "denied"),
        (AuditRecord.action.startswith("auth."), "authentication"),
        (AuditRecord.action.startswith("inventory."), "configuration"),
        (AuditRecord.action.startswith("lab."), "simulation"),
        else_="administration",
    )
    monitor_category = case(
        (MonitorAccessEvent.action == "control_conflict", "denied"),
        (MonitorAccessEvent.kind == "configuration", "configuration"),
        (or_(MonitorAccessEvent.action.in_(("start", "pause", "stop", "reset")),
             MonitorAccessEvent.action.startswith("send_", autoescape=True)), "simulation"),
        else_="monitor",
    )
    return union_all(
        db.select(AuditRecord.id.label("record_id"), literal("audit").label("origin"),
                  AuditRecord.occurred_at.label("stamp"), AuditRecord.action.label("action"),
                  Account.username.label("username"), literal(None).label("device"),
                  audit_category.label("category"), AuditRecord.details.label("details"))
        .outerjoin(Account, AuditRecord.actor_id == Account.id),
        db.select(MonitorAccessEvent.id, literal("monitor"), MonitorAccessEvent.occurred_at,
                  MonitorAccessEvent.action, Account.username, MonitorAccessEvent.device_code,
                  monitor_category, MonitorAccessEvent.details)
        .join(Account, MonitorAccessEvent.account_id == Account.id),
    ).subquery()


def activities(limit, username="", category="", offset=0):
    entries = history_query()
    query = db.select(entries)
    if username:
        query = query.where(entries.c.username == username)
    if category:
        query = query.where(entries.c.category == category)
    return db.session.execute(query.order_by(entries.c.stamp.desc(), entries.c.origin, entries.c.record_id.desc())
                              .offset(offset).limit(limit)).all()


@access.get("/user-access")
@require_account(*AUDIT)
def dashboard():
    now = int(time())
    query = db.select(LoginSession).options(joinedload(LoginSession.account))
    state = request.args.get("state")
    if state == "active":
        query = query.where(LoginSession.expires_at > now)
    elif state == "expired":
        query = query.where(LoginSession.expires_at <= now)
    page = db.paginate(query.order_by((LoginSession.expires_at > now).desc(), LoginSession.last_activity_at.desc()),
                       per_page=25, max_per_page=25)
    rows = []
    active = {item.token_digest for item in page.items if item.expires_at > now}
    devices = {}
    for model in (MonitorView, ControlLease):
        records = db.session.scalars(db.select(model).join(VirtualDevice, VirtualDevice.code == model.device_code)
            .where(model.login_digest.in_(active), model.expires_at > now, VirtualDevice.archived.is_(False)))
        for record in records:
            devices.setdefault((model, record.login_digest), set()).add(record.device_code)
    for item in page.items:
        rows.append((item, sorted(devices.get((MonitorView, item.token_digest), ())),
                     sorted(devices.get((ControlLease, item.token_digest), ()))))
    current = db.session.get(LoginSession, digest(session["login"]))
    return render_template("user_access.html", current_id=current.public_id if current else None, rows=rows, page=page, now=now, state=state or "",
                           recent=activities(8), denied=activities(6, category="denied"))


@access.get("/access-history")
@require_account(*AUDIT)
def history():
    username = request.args.get("user", "").strip()[:64]
    category = request.args.get("category", "")
    page = request.args.get("page", 1, type=int)
    if not 1 <= page <= 10000:
        abort(404)
    rows = activities(31, username, category, (page - 1) * 30)
    return render_template("access_history.html", rows=rows[:30], page=page, has_next=len(rows) > 30,
                           username=username, category=category, categories=CATEGORIES)


@access.post("/user-access/<uuid:public_id>/revoke")
@require_account(*MANAGEMENT)
def revoke(public_id):
    check_csrf()
    try:
        if request.form.get("confirm") != "yes":
            raise ValueError("Confirm session revocation.")
        reason = justification()
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("access.dashboard"), code=303)
    begin_write()
    now = int(time())
    record = db.session.scalar(db.select(LoginSession).filter_by(public_id=str(public_id)))
    if not record or record.expires_at <= now:
        abort(404)
    if record.token_digest == digest(session["login"]):
        flash("Use Sign out to end your own session.", "error")
        return redirect(url_for("access.dashboard"), code=303)
    release_login(record.token_digest, now)
    audit("auth.session_revoked", g.account.id, now, affected_user=record.account.username,
          started_at=record.started_at, last_activity_at=record.last_activity_at, justification=reason)
    db.session.delete(record)
    db.session.commit()
    flash("Session revoked and its monitor control leases released.")
    return redirect(url_for("access.dashboard"), code=303)
