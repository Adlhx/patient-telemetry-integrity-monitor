from datetime import UTC, datetime
from time import time

from flask import Blueprint, abort, g, render_template, request
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from .auth import require_account
from .models import (
    Account, AuditRecord, IntegrityEvent, Role, SyntheticPatient, Transmission,
    VerifiedObservation, VirtualDevice, Ward, db,
)
from .navigation import AUDIT, MANAGEMENT, PLANNED, SECURITY, navigation_context
from .telemetry import OUTCOMES

views = Blueprint("views", __name__)
views.app_context_processor(navigation_context)


@views.app_template_filter("utc_time")
def utc_time(value: int) -> str:
    return datetime.fromtimestamp(value, UTC).strftime("%d %b %Y · %H:%M:%S")


@views.app_template_filter("age")
def age(value: int) -> str:
    elapsed = max(0, int(time()) - value)
    if elapsed < 60:
        return f"{elapsed}s ago"
    if elapsed < 3600:
        return f"{elapsed // 60}m ago"
    if elapsed < 86400:
        return f"{elapsed // 3600}h ago"
    return f"{elapsed // 86400}d ago"


@views.get("/")
@require_account()
def overview():
    monitors = {
        device: (ward, patient) for device, ward, patient in db.session.execute(
            db.select(VirtualDevice.code, Ward.name, SyntheticPatient.code)
            .join_from(VirtualDevice, SyntheticPatient).join_from(SyntheticPatient, Ward).order_by(VirtualDevice.code)
        )
    }
    latest = {}
    for sender in monitors:
        latest[sender] = db.session.scalar(
            db.select(VerifiedObservation).filter_by(sender=sender)
            .order_by(VerifiedObservation.sequence.desc()).limit(1)
        )
    selected = request.args.get("monitor")
    if selected not in monitors:
        selected = next((sender for sender in monitors if latest[sender]), next(iter(monitors), None))
    readings = list(db.session.scalars(
        db.select(VerifiedObservation).filter_by(sender=selected)
        .order_by(VerifiedObservation.sequence.desc()).limit(24)
    ))
    return render_template("overview.html", monitors=monitors, latest=latest, selected=selected,
                           chart_points=[
                               [datetime.fromtimestamp(row.sent_at, UTC).strftime("%d %b %H:%M:%S"),
                                row.resource["valueQuantity"]["value"]]
                               for row in reversed(readings)
                           ])


@views.get("/transmissions")
@require_account(*SECURITY)
def transmissions():
    outcome = request.args.get("outcome", "")
    sender = request.args.get("sender", "").strip().upper()[:32]
    query = db.select(Transmission)
    if outcome in OUTCOMES:
        query = query.filter_by(outcome=outcome)
    if sender:
        query = query.where(Transmission.sender.contains(sender, autoescape=True))
    page = db.paginate(query.order_by(Transmission.id.desc()), per_page=25, max_per_page=25)
    counts = dict(db.session.execute(
        db.select(Transmission.outcome, func.count()).group_by(Transmission.outcome)
    ).all())
    return render_template(
        "transmissions.html", page=page, counts=counts, outcomes=OUTCOMES,
        selected_outcome=outcome, sender=sender,
    )


@views.get("/hospital")
@require_account()
def hospital():
    patients = db.session.execute(
        db.select(Ward.name, SyntheticPatient.code, VirtualDevice.code)
        .join_from(Ward, SyntheticPatient, isouter=True)
        .join_from(SyntheticPatient, VirtualDevice, isouter=True)
        .order_by(Ward.name, SyntheticPatient.code, VirtualDevice.code)
    ).all()
    return render_template("records.html", title="Virtual hospital", headings=("Ward", "Patient ID", "Monitor"),
                           rows=patients, empty="No synthetic wards are registered.")


@views.get("/monitors")
@require_account()
def monitors():
    devices = db.session.execute(
        db.select(VirtualDevice.code, SyntheticPatient.code, Ward.name)
        .join_from(VirtualDevice, SyntheticPatient).join_from(SyntheticPatient, Ward).order_by(VirtualDevice.code)
    ).all()
    return render_template("records.html", title="Synthetic monitors", headings=("Monitor", "Patient ID", "Ward"),
                           rows=devices, empty="No synthetic monitors are registered.")


@views.get("/integrations/fhir")
@require_account()
def fhir():
    return render_template("fhir.html")


@views.get("/integrity")
@require_account(*SECURITY)
def integrity():
    page = db.paginate(
        db.select(IntegrityEvent).order_by(IntegrityEvent.id.desc()), per_page=25, max_per_page=25,
    )
    rows = [(str(event.transmission_id), OUTCOMES.get(event.reason, event.reason), utc_time(event.recorded_at))
            for event in page.items]
    return render_template("records.html", title="Integrity verification",
                           headings=("Transmission", "Rejection reason", "Recorded · UTC"), rows=rows,
                           empty="No rejected transmissions recorded.", page=page)


@views.get("/roles")
@require_account(*MANAGEMENT)
def roles():
    rows = db.session.execute(
        db.select(Role.label, func.count(Account.id)).outerjoin(Account)
        .group_by(Role.code, Role.label).order_by(Role.label)
    ).all()
    return render_template("records.html", title="Roles and permissions", headings=("Role", "Local accounts"),
                           rows=rows, empty="No roles are registered.")


@views.get("/audit")
@require_account(*AUDIT)
def audit():
    page = db.paginate(
        db.select(AuditRecord).options(joinedload(AuditRecord.actor)).order_by(AuditRecord.id.desc()),
        per_page=25, max_per_page=25,
    )
    labels = {
        "auth.login": "Sign-in accepted", "auth.login_denied": "Sign-in denied",
        "auth.logout": "Signed out", "setup.account_created": "Administrator created by setup",
        "cli.account_created": "Account created by CLI",
    }
    rows = [(utc_time(event.occurred_at), event.actor.username if event.actor else "—",
             labels.get(event.action, event.action)) for event in page.items]
    return render_template("records.html", title="Audit log", headings=("When · UTC", "Account", "Action"),
                           rows=rows, empty="No audit records are available.", page=page)


@views.get("/modules/<slug>")
@require_account()
def planned(slug: str):
    page = PLANNED.get(slug)
    if page is None:
        abort(404)
    if page.roles and g.account.role not in page.roles:
        abort(403)
    return render_template("planned.html", title=page.title)
