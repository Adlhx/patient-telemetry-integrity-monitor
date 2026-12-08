import json
from datetime import UTC, datetime
from time import time

from flask import Blueprint, current_app, abort, g, jsonify, render_template, request, url_for
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from .auth import require_account
from .models import (
    Account, AuditRecord, DatasetObservation, DatasetReplay, GeneratedReading, InvestigationCase, SecondaryDataset, IntegrityEvent, Role, SecurityEvent, SyntheticPatient, Transmission,
    VerifiedObservation, VirtualDevice, Ward, db,
)
from .navigation import AUDIT, MANAGEMENT, PLANNED, SECURITY, navigation_context
from .secondary import replay_details
from .monitor_views import latest_transmission, latest_verified, rejection_notice
from .telemetry import reading_values
from .transmission import OUTCOMES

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
    inventory = db.session.execute(
        db.select(VirtualDevice, Ward.name, SyntheticPatient.code)
        .join_from(VirtualDevice, SyntheticPatient).join_from(SyntheticPatient, Ward)
        .where(VirtualDevice.archived.is_(False)).order_by(VirtualDevice.code)
    ).all()
    monitors = {device.code: (ward, patient) for device, ward, patient in inventory}
    latest = {device.code: latest_verified(device) for device, _, _ in inventory}
    rejected = {device.code: rejection_notice(latest_transmission(device)) for device, _, _ in inventory}
    replay = {item.device_code: replay_details(item) for item in db.session.scalars(db.select(DatasetReplay))}
    generated = {device.code: db.session.scalar(db.select(GeneratedReading).filter_by(
        device_code=device.code, run=device.run,
    ).order_by(GeneratedReading.id.desc()).limit(1)) for device, _, _ in inventory if device.code in replay or not current_app.config["RESEARCH_MODE"]}
    selected = request.args.get("monitor")
    if selected not in monitors:
        selected = next((sender for sender in monitors if latest[sender]), next(iter(monitors), None))
    readings = []
    if selected and latest[selected]:
        query = db.select(VerifiedObservation).where(
            VerifiedObservation.sender == selected,
            VerifiedObservation.resource["subject"]["reference"].as_string() == f"Patient/{monitors[selected][1]}",
        )
        if selected in replay:
            assignment = db.session.get(DatasetReplay, selected)
            query = query.where(VerifiedObservation.resource["extension"][0]["extension"][0]["valueString"].as_string()
                                == assignment.dataset.checksum)
        readings = db.session.scalars(query.order_by(VerifiedObservation.sequence.desc()).limit(24)).all()
    counts = dict(db.session.execute(db.select(Transmission.outcome, func.count())
        .where(Transmission.source_row_id.is_not(None)).group_by(Transmission.outcome)).all())
    overview_metrics = {
        "Uploaded datasets": db.session.scalar(db.select(func.count()).select_from(SecondaryDataset).where(SecondaryDataset.archived_at.is_(None))),
        "Active dataset-backed monitors": sum(device.state == "running" and device.code in replay for device, _, _ in inventory),
        "Observations replayed": db.session.scalar(db.select(func.count()).select_from(GeneratedReading).where(GeneratedReading.source_row_id.is_not(None))),
        "Messages transmitted": sum(counts.values()), "Messages verified": counts.get("verified", 0),
        "Messages rejected": sum(counts.values()) - counts.get("verified", 0),
        "Security events": db.session.scalar(db.select(func.count()).select_from(SecurityEvent)),
        "Open investigations": db.session.scalar(db.select(func.count()).select_from(InvestigationCase).where(InvestigationCase.status != "closed")),
    }
    return render_template(
        "overview.html", monitors=monitors, latest=latest, generated=generated, rejected=rejected, selected=selected,
        replay=replay, overview_metrics=overview_metrics, research_only=current_app.config["RESEARCH_MODE"],
        reading_values=reading_values, chart_points=[
            [datetime.fromtimestamp(row.sent_at, UTC).strftime("%d %b %H:%M:%S"),
             reading_values(row.resource).get("heart_rate")] for row in reversed(readings)
            if "heart_rate" in reading_values(row.resource)
        ],
    )


@views.get("/transmissions")
@require_account(*SECURITY)
def transmissions():
    outcome = request.args.get("outcome", "")
    sender = request.args.get("sender", "").strip().upper()[:32]
    protocol = request.args.get("protocol", "")
    query = db.select(Transmission)
    if protocol in {"FHIR", "HL7"}:
        query = query.filter_by(protocol=protocol)
    if outcome in OUTCOMES:
        query = query.filter_by(outcome=outcome)
    if sender:
        query = query.where(Transmission.sender.contains(sender, autoescape=True))
    page = db.paginate(query.order_by(Transmission.id.desc()), per_page=25, max_per_page=25)
    counts = dict(db.session.execute(
        db.select(Transmission.outcome, func.count()).group_by(Transmission.outcome)
    ).all())
    if request.args.get("feed") == "1":
        return jsonify({
            "entries": [
                {"id": entry.id, "href": url_for("views.transmission_detail", entry_id=entry.id),
                 "received": utc_time(entry.received_at), "protocol": entry.protocol, "sender": entry.sender,
                 "source": entry.source, "destination": entry.destination,
                 "duration": duration(entry.processing_us), "status": OUTCOMES[entry.outcome],
                 "verified": entry.outcome == "verified"} for entry in page.items
            ],
            "totals": [sum(counts.values()), counts.get("verified", 0)],
            "next": url_for("views.transmissions", page=page.next_num, outcome=outcome,
                            protocol=protocol, sender=sender) if page.has_next else None,
        })
    return render_template(
        "transmissions.html", page=page, counts=counts, outcomes=OUTCOMES,
        selected_outcome=outcome, sender=sender, protocol=protocol,
    )


@views.app_template_filter("duration")
def duration(microseconds: int | None) -> str:
    return f"{microseconds / 1000:.3f} ms" if microseconds is not None else "—"


@views.get("/transmissions/<int:entry_id>")
@require_account(*SECURITY)
def transmission_detail(entry_id: int):
    entry = db.get_or_404(Transmission, entry_id)
    accepted = None
    if entry.message_id and entry.outcome == "verified":
        accepted = db.session.get(VerifiedObservation, entry.message_id)
    security_event = db.session.scalar(db.select(SecurityEvent).filter_by(transmission_id=entry.id))
    integrity_event = db.session.scalar(db.select(IntegrityEvent).filter_by(transmission_id=entry.id))
    source_row = db.session.get(DatasetObservation, entry.source_row_id) if entry.source_row_id else None
    return render_template("transmission_detail.html", source_row=source_row, entry=entry, outcome=OUTCOMES[entry.outcome], security_event=security_event,
                           integrity_event=integrity_event,
                           resource=json.dumps(accepted.resource, indent=2) if accepted else None)


@views.get("/integrations/hl7")
@require_account()
def hl7():
    return render_template("hl7.html")


@views.get("/hospital")
@require_account()
def hospital():
    wards = db.session.scalars(db.select(Ward).order_by(Ward.name)).all()
    patients = db.session.scalars(db.select(SyntheticPatient).order_by(SyntheticPatient.code)).all()
    devices = db.session.scalars(db.select(VirtualDevice).filter_by(archived=False).order_by(VirtualDevice.code)).all()
    return render_template("hospital.html", wards=wards, patients=patients, devices=devices)


@views.get("/monitors")
@require_account()
def monitors():
    devices = db.session.execute(
        db.select(VirtualDevice, SyntheticPatient.code, Ward.name)
        .join_from(VirtualDevice, SyntheticPatient).join_from(SyntheticPatient, Ward)
        .where(VirtualDevice.archived.is_(False)).order_by(VirtualDevice.code)
    ).all()
    return render_template("devices.html", devices=devices)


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
