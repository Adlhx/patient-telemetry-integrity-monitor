from datetime import UTC, date, datetime, time as clock_time, timedelta
from time import time
from uuid import uuid4

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from sqlalchemy.orm import joinedload

from .auth import check_csrf, require_account
from .investigation import (
    OPEN, STATES, WRITERS, WorkflowError, apply, assignment, case_evidence, case_events,
    fixture_comparison, log_action, progress, reviewer_allowed, text_value,
)
from .models import Account, CaseActivity, CaseEvent, InvestigationCase, MonitorAccessEvent, SecurityEvent, SimulationRun, VirtualDevice, db
from .navigation import AUDIT
from .security_events import CLASSIFICATIONS
from .simulator import begin_write

cases = Blueprint("cases", __name__)


def filters():
    return {key: request.args.get(key, "").strip() for key in (
        "status", "investigator", "device", "protocol", "since", "until", "classification",
    )}


def date_window(query, column, selected):
    for key, through in (("since", False), ("until", True)):
        if not selected[key]:
            continue
        try:
            boundary = date.fromisoformat(selected[key]) + timedelta(days=int(through))
            stamp = int(datetime.combine(boundary, clock_time.min, tzinfo=UTC).timestamp())
        except (ValueError, OverflowError):
            abort(400)
        query = query.where(column < stamp if through else column >= stamp)
    return query


def form_options():
    return {
        "devices": db.session.scalars(db.select(VirtualDevice.code).order_by(VirtualDevice.code)).all(),
        "investigators": db.session.scalars(db.select(Account).where(Account.role.in_(WRITERS))
                                           .order_by(Account.username)).all(),
        "protocols": {"AUTH": "Web authentication", "FHIR": "FHIR R4", "HL7": "HL7 v2 / MLLP"},
    }


@cases.get("/security-events")
@require_account(*AUDIT)
def events():
    selected = filters()
    query = date_window(db.select(SecurityEvent), SecurityEvent.detected_at, selected)
    for key, field in (("device", SecurityEvent.device_code), ("protocol", SecurityEvent.protocol),
                       ("classification", SecurityEvent.classification)):
        if selected[key]:
            query = query.where(field == selected[key])
    page = db.paginate(query.order_by(SecurityEvent.id.desc()), per_page=25, max_per_page=25)
    return render_template("security_events.html", page=page, selected=selected, classifications=CLASSIFICATIONS,
                           can_write=g.account.role in WRITERS, **form_options())


@cases.get("/investigations")
@require_account(*AUDIT)
def index():
    selected = filters()
    query = date_window(db.select(InvestigationCase), InvestigationCase.detected_at, selected)
    if selected["status"]:
        query = query.where(InvestigationCase.status == selected["status"])
    if selected["investigator"]:
        query = query.join(InvestigationCase.investigator).where(Account.username == selected["investigator"])
    if selected["device"] or selected["protocol"]:
        linked = db.select(CaseEvent.case_id).join(SecurityEvent)
        if selected["device"]:
            linked = linked.where(SecurityEvent.device_code == selected["device"])
        if selected["protocol"]:
            linked = linked.where(SecurityEvent.protocol == selected["protocol"])
        query = query.where(InvestigationCase.id.in_(linked))
    page = db.paginate(query.order_by(InvestigationCase.id.desc()), per_page=25, max_per_page=25)
    return render_template("investigation_index.html", page=page, selected=selected, states=STATES,
                           **form_options())


def selected_events():
    source = request.form if request.method == "POST" else request.args
    ids = source.getlist("event_id")
    if len(ids) > 25 or any(not item.isascii() or not item.isdecimal() or len(item) > 18 for item in ids):
        abort(400)
    numeric = {int(item) for item in ids}
    items = db.session.scalars(db.select(SecurityEvent).where(SecurityEvent.id.in_(numeric))
                               .order_by(SecurityEvent.detected_at, SecurityEvent.id)).all()
    if len(items) != len(numeric):
        abort(404)
    return items


@cases.route("/investigations/new", methods=["GET", "POST"])
@require_account(*WRITERS)
def create():
    if request.method == "POST":
        check_csrf()
        begin_write()
    linked = selected_events()
    if not linked:
        flash("Select at least one security event to open a case.", "error")
        return redirect(url_for("cases.events"), code=303)
    if request.method == "POST":
        try:
            title = text_value("title", "Case title", 5, 160)
            description = text_value("description", "Case description", 20)
            investigator, due = assignment()
            now = int(time())
            reference = f"MG-{datetime.fromtimestamp(now, UTC).year}-{uuid4().hex[:12].upper()}"
            case = InvestigationCase(
                reference=reference, title=title, description=description, detected_at=linked[0].detected_at,
                created_at=now, investigator_id=investigator.id if investigator else None, due_date=due,
                status="detected", independent_review=request.form.get("review") != "standard",
            )
            db.session.add(case)
            db.session.flush()
            db.session.add_all(CaseEvent(case_id=case.id, event_id=event.id) for event in linked)
            log_action(case, "opened", f"Opened from {len(linked)} security event(s) · "
                       f"{investigator.username if investigator else 'Unassigned'} · Due {due or '—'}.", now)
            db.session.commit()
            return redirect(url_for("cases.detail", reference=reference), code=303)
        except WorkflowError as error:
            db.session.rollback()
            flash(str(error), "error")
    return render_template("investigation_new.html", linked=linked, classifications=CLASSIFICATIONS, **form_options())


def load_case(reference):
    return db.one_or_404(db.select(InvestigationCase).filter_by(reference=reference))


def session_context(events):
    groups = {}
    for event in events:
        if not event.device_code:
            continue
        entries = db.session.scalars(db.select(MonitorAccessEvent).options(joinedload(MonitorAccessEvent.account))
             .where(MonitorAccessEvent.device_code == event.device_code,
                    MonitorAccessEvent.occurred_at.between(event.detected_at - 900, event.detected_at + 900))
             .order_by(MonitorAccessEvent.occurred_at.desc(), MonitorAccessEvent.id.desc()).limit(12)).all()
        groups.update({entry.id: entry for entry in entries})
    return sorted(groups.values(), key=lambda entry: (entry.occurred_at, entry.id), reverse=True)[:24]


@cases.get("/investigations/<reference>")
@require_account(*AUDIT)
def detail(reference):
    case = load_case(reference)
    linked = case_events(case.id)
    evidence = case_evidence(case.id)
    timeline = db.session.scalars(db.select(CaseActivity).options(joinedload(CaseActivity.actor)).filter_by(
        case_id=case.id,
    ).order_by(CaseActivity.id)).all()
    comparisons = {}
    uploaded_pairs = {}
    for item in evidence:
        if item.event_id is not None and item.kind in {"original", "received"}:
            uploaded_pairs.setdefault(item.event_id, {})[item.kind] = item
    operators = {}
    for item in linked:
        comparison = fixture_comparison(item)
        if comparison:
            comparisons[item.id] = comparison
        message = item.transmission
        if message and message.simulation_id:
            run = db.session.get(SimulationRun, message.simulation_id)
            operator = db.session.get(Account, run.operator_id) if run else None
            if operator:
                operators[item.id] = operator.username
    stages = progress(case, evidence)
    can_write = g.account.role in WRITERS
    return render_template(
        "investigation_detail.html", case=case, linked=linked, evidence=evidence, timeline=timeline,
        comparisons=comparisons, uploaded_pairs=uploaded_pairs, operators=operators,
        sessions=session_context(linked), stages=stages,
        percent=20 * sum(done for _, done in stages), states=STATES, classifications=CLASSIFICATIONS,
        can_write=can_write, editable=can_write and case.status in OPEN,
        can_review=can_write and reviewer_allowed(case), **form_options(),
    )


@cases.post("/investigations/<reference>/actions")
@require_account(*WRITERS)
def action(reference):
    request.max_content_length = 65536
    check_csrf()
    begin_write()
    case = load_case(reference)
    try:
        apply(case, request.form.get("action"), int(time()))
        db.session.commit()
        flash("Investigation updated.")
    except WorkflowError as error:
        db.session.rollback()
        begin_write()
        log_action(case, "action_denied", str(error), int(time()))
        db.session.commit()
        flash(str(error), "error")
    return redirect(url_for("cases.detail", reference=reference), code=303)


@cases.get("/modules/incidents")
@require_account(*AUDIT)
def legacy_incidents():
    return redirect(url_for("cases.events"))


@cases.get("/modules/investigations")
@require_account(*AUDIT)
def legacy_investigations():
    return redirect(url_for("cases.index"))
