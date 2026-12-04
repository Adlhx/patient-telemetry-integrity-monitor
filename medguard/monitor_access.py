from dataclasses import dataclass
from uuid import UUID

from flask import abort, g, session
from sqlalchemy import delete, or_, select

from .auth import digest
from .models import Account, ControlLease, LoginSession, MonitorAccessEvent, MonitorView, SyntheticPatient, VirtualDevice, db

VIEW_SECONDS = 30
CONTROL_SECONDS = 30


@dataclass(frozen=True)
class Visitor:
    account_id: int
    login_digest: str
    tab_id: str
    role: str


def visitor(tab_id: str) -> Visitor:
    try:
        if str(UUID(tab_id)) != tab_id:
            abort(400)
    except (ValueError, TypeError, AttributeError):
        abort(400)
    return Visitor(g.account.id, digest(session["login"]), tab_id, g.account.role)


def event(device, account_id: int, kind: str, action: str, now: int, details: dict | None = None) -> None:
    ward_code = db.session.get(SyntheticPatient, device.patient_code).ward_code
    db.session.add(MonitorAccessEvent(
        device_code=device.code, ward_code=ward_code, account_id=account_id, kind=kind,
        action=action, occurred_at=now, details=details,
    ))


def owns(lease, actor: Visitor) -> bool:
    return bool(lease and lease.login_digest == actor.login_digest and lease.tab_id == actor.tab_id)


def active_logins(now: int):
    return select(LoginSession.token_digest).where(LoginSession.expires_at > now)


def expiry_filter(model, now):
    return or_(model.expires_at <= now, model.login_digest.not_in(active_logins(now)))


def expire_sessions(now: int) -> None:
    db.session.execute(delete(MonitorView).where(expiry_filter(MonitorView, now)))
    for lease in db.session.scalars(select(ControlLease).where(expiry_filter(ControlLease, now))).all():
        event(db.session.get(VirtualDevice, lease.device_code), lease.account_id, "control", "control_expired", now)
        db.session.delete(lease)
    db.session.flush()


def release_login(login_digest: str, now: int) -> None:
    db.session.execute(delete(MonitorView).where(MonitorView.login_digest == login_digest))
    for lease in db.session.scalars(select(ControlLease).where(ControlLease.login_digest == login_digest)).all():
        event(db.session.get(VirtualDevice, lease.device_code), lease.account_id, "control", "control_released", now)
        db.session.delete(lease)


def heartbeat(device, actor: Visitor, now: int, keep_control: bool) -> None:
    key = (device.code, actor.login_digest, actor.tab_id)
    view = db.session.get(MonitorView, key)
    if view is None:
        view = MonitorView(device_code=device.code, login_digest=actor.login_digest, tab_id=actor.tab_id,
                           account_id=actor.account_id)
        db.session.add(view)
    view.expires_at = now + VIEW_SECONDS
    lease = db.session.get(ControlLease, device.code)
    if keep_control and actor.role in ("administrator", "lab-operator") and owns(lease, actor):
        lease.expires_at = now + CONTROL_SECONDS


def active_viewers(code: str, now: int) -> list[str]:
    return list(db.session.scalars(
        select(Account.username).join(MonitorView, MonitorView.account_id == Account.id)
        .where(MonitorView.device_code == code, MonitorView.expires_at > now,
               MonitorView.login_digest.in_(active_logins(now))).distinct().order_by(Account.username)
    ))


def live_lease(code: str, now: int):
    return db.session.scalar(select(ControlLease).where(
        ControlLease.device_code == code, ControlLease.expires_at > now,
        ControlLease.login_digest.in_(active_logins(now)),
    ))
