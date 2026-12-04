import hashlib
import json
from datetime import date

from flask import g, request

from .models import (
    Account, AuditRecord, CaseActivity, CaseEvent, CaseEvidence, SimulationRun, Transmission, db,
)
from .security_events import CLASSIFICATIONS

WRITERS = ("administrator", "security-analyst", "investigator")
STATES = {
    "detected": "Detected", "triaged": "Triaged", "investigating": "Investigating",
    "awaiting_review": "Awaiting Review", "resolved": "Resolved", "closed": "Closed", "reopened": "Reopened",
}
OPEN = ("detected", "triaged", "investigating", "reopened")


class WorkflowError(ValueError):
    pass


def text_value(name, label, minimum=12, maximum=3000):
    value = request.form.get(name, "").strip()
    if len(" ".join(value.split())) < minimum or len(value) > maximum:
        raise WorkflowError(f"{label} must contain {minimum}–{maximum} characters.")
    return value


def assignment():
    raw = request.form.get("investigator", "")
    account = db.session.get(Account, int(raw)) if raw.isascii() and raw.isdecimal() and len(raw) <= 10 else None
    if raw and (account is None or account.role not in WRITERS):
        raise WorkflowError("Choose an authorised investigator.")
    try:
        due = date.fromisoformat(request.form["due_date"]) if request.form.get("due_date") else None
    except ValueError as error:
        raise WorkflowError("Enter a valid due date.") from error
    return account, due


def case_events(case_id):
    return [item.event for item in db.session.scalars(db.select(CaseEvent).filter_by(case_id=case_id)
                                                    .order_by(CaseEvent.event_id))]


def case_evidence(case_id):
    return db.session.scalars(db.select(CaseEvidence).filter_by(case_id=case_id).order_by(CaseEvidence.id)).all()


def fixture_comparison(event):
    message = event.transmission
    if not message or not message.simulation_id:
        return None
    run = db.session.get(SimulationRun, message.simulation_id)
    if not run:
        return None
    ids = db.session.scalars(db.select(Transmission.id).filter_by(simulation_id=run.id)
                             .order_by(Transmission.id)).all()
    if message.fixture_attempt is not None:
        attempt = next((item for item in run.attempts if item.get("ordinal") == message.fixture_attempt), None)
        if attempt:
            return {"run": run.id, "original": attempt.get("original"), "received": attempt.get("received"),
                    "differences": attempt.get("changes", []), "operator_id": run.operator_id}
        return None
    delivered = [attempt for attempt in run.attempts if attempt.get("received") is not None]
    if message.id in ids and ids.index(message.id) < len(delivered):
        attempt = delivered[ids.index(message.id)]
        return {"run": run.id, "original": attempt.get("original"), "received": attempt.get("received"),
                "differences": attempt.get("changes", []), "operator_id": run.operator_id}
    return None


def evidence_snapshot(event):
    message = event.transmission
    return {
        "event": event.id, "classification": CLASSIFICATIONS[event.classification],
        "detected_at": event.detected_at, "protocol": event.protocol, "device": event.device_code,
        "source": event.source, "transmission": event.transmission_id,
        "message_id": message.message_id if message else None,
        "result": message.outcome if message else "Sign-in denied",
        "request": message.request_summary if message else None,
        "response": message.response_summary if message else None,
        "trusted_fixture_comparison": fixture_comparison(event),
    }


def progress(case, evidence):
    return [
        ("Incident recorded", True),
        ("Evidence preserved", bool(evidence)),
        ("Original and received message compared" if case.comparison_kind != "not_applicable" else
         "Message comparison applicability documented", bool(case.comparison)),
        ("Findings and cause documented", bool(case.findings and case.cause)),
        ("Resolution reviewed and approved", bool(case.reviewer_id and case.reviewed_at is not None)),
    ]


def log_action(case, action, summary, now):
    db.session.add(CaseActivity(case_id=case.id, actor_id=g.account.id, action=action, text=summary, occurred_at=now))
    db.session.add(AuditRecord(actor_id=g.account.id, action=f"investigation.{action}", occurred_at=now))


def add_evidence(case, now):
    events = {event.id: event for event in case_events(case.id)}
    event_id = request.form.get("event_id", type=int)
    event = events.get(event_id)
    kind = request.form.get("kind")
    if kind == "snapshot":
        if not event:
            raise WorkflowError("Select a security event linked to this case.")
        if db.session.scalar(db.select(CaseEvidence.id).filter_by(case_id=case.id, kind=kind, event_id=event.id)):
            raise WorkflowError("This security event already has a preserved snapshot.")
        label = f"Security event #{event.id} snapshot"
        content = json.dumps(evidence_snapshot(event), ensure_ascii=True, indent=2)
    elif kind in {"note", "original", "received"}:
        if kind != "note" and (not event or not event.transmission_id):
            raise WorkflowError("Attach an original or received copy to a linked telemetry event.")
        label = text_value("label", "Evidence title", 4, 160)
        upload = request.files.get("attachment")
        if upload and upload.filename:
            if not upload.filename.lower().endswith((".txt", ".json", ".log", ".hl7")):
                raise WorkflowError("Attach a UTF-8 text, JSON, log or HL7 file.")
            raw = upload.stream.read(4097)
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError as error:
                raise WorkflowError("Attach a valid UTF-8 file.") from error
            if len(raw) > 4096 or len(" ".join(content.split())) < 20:
                raise WorkflowError("Use a text attachment of 20 meaningful characters to 4096 bytes.")
        else:
            content = text_value("content", "Evidence content", 20, 4096)
        if event_id is not None and not event:
            raise WorkflowError("Select a security event linked to this case.")
    else:
        raise WorkflowError("Choose an evidence type.")
    if kind in {"original", "received"} and case.comparison:
        case.comparison = case.comparison_kind = None
        log_action(case, "comparison_reset", "A new message copy was attached. Record the comparison again.", now)
    db.session.add(CaseEvidence(case_id=case.id, actor_id=g.account.id, event_id=event_id, kind=kind, label=label,
                                content=content, sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
                                recorded_at=now))
    log_action(case, "evidence_added", label, now)


def compare(case, evidence, now):
    linked = case_events(case.id)
    events = [event for event in linked if event.transmission_id]
    for event in linked:
        if not event.transmission_id and not any(item.kind == "snapshot" and item.event_id == event.id for item in evidence):
            raise WorkflowError(f"Preserve the sign-in decision snapshot for event #{event.id}.")
    for event in events:
        captured = [item for item in evidence if item.event_id == event.id]
        snapshot = next((item for item in captured if item.kind == "snapshot"), None)
        retained = json.loads(snapshot.content)["trusted_fixture_comparison"] if snapshot else None
        manual_pair = {"original", "received"} <= {item.kind for item in captured}
        if not ((retained and retained["original"] and retained["received"]) or manual_pair):
            raise WorkflowError(f"Preserve an original and received pair for event #{event.id} before comparing.")
    if not evidence:
        raise WorkflowError("Preserve case evidence before documenting the comparison.")
    case.comparison_kind = "compared" if events else "not_applicable"
    case.comparison = text_value("comparison", "Comparison and source notes", 20)
    log_action(case, "comparison_recorded", case.comparison, now)


def reviewer_allowed(case):
    if not case.independent_review:
        return True
    actor = g.account.id
    if actor in (case.investigator_id, case.submitted_by):
        return False
    contribution = db.session.scalar(db.select(CaseActivity.id).filter(
        CaseActivity.case_id == case.id, CaseActivity.actor_id == actor,
        CaseActivity.action.in_(("findings_recorded", "review_submitted")),
    ).limit(1))
    return contribution is None


def move(case, action, now):
    source = case.status
    transitions = {
        "triage": ("triaged", ("detected",)),
        "start": ("investigating", ("triaged", "reopened")),
        "submit": ("awaiting_review", ("investigating",)),
        "approve": ("resolved", ("awaiting_review",)),
        "return": ("investigating", ("awaiting_review",)),
        "close": ("closed", ("resolved",)),
        "reopen": ("reopened", ("resolved", "closed")),
    }
    target, allowed = transitions[action]
    if source not in allowed:
        raise WorkflowError("This action is unavailable in the current workflow status.")
    summary = f"{STATES[source]} → {STATES[target]}"
    if action == "start" and not case.investigator_id:
        raise WorkflowError("Assign an investigator before starting the investigation.")
    if action in {"submit", "approve", "close"}:
        stages = progress(case, case_evidence(case.id))
        if not all(complete for _, complete in stages[:4]) or not case.recommendation or not case.resolution:
            raise WorkflowError("Complete the required evidence, comparison, findings, corrective action and resolution.")
    if action == "submit":
        case.submitted_by = g.account.id
    elif action in {"approve", "return"}:
        if not reviewer_allowed(case):
            raise WorkflowError("This case requires review by a different investigator.")
        note = text_value("note", "Review decision notes", 20)
        summary += f" · {note}"
        if action == "approve":
            case.reviewer_id, case.reviewed_at, case.review_notes = g.account.id, now, note
    elif action == "close":
        if case.reviewer_id is None:
            raise WorkflowError("Obtain approval before closing the case.")
        note = text_value("note", "Closure notes", 20)
        case.closed_by, case.closed_at, case.closure_notes = g.account.id, now, note
        summary += f" · {note}"
    elif action == "reopen":
        note = text_value("note", "Reason for reopening", 20)
        case.reviewer_id = case.reviewed_at = case.review_notes = None
        case.closed_by = case.closed_at = case.closure_notes = case.submitted_by = None
        summary += f" · {note}"
    case.status = target
    log_action(case, {"submit": "review_submitted", "approve": "review_approved",
                      "return": "review_returned"}.get(action, action), summary, now)


def apply(case, action, now):
    if action in {"triage", "start", "submit", "approve", "return", "close", "reopen"}:
        move(case, action, now)
        return
    if action in {"comment", "note"}:
        log_action(case, action, text_value("note", action.capitalize(), 4), now)
        return
    if case.status not in OPEN:
        raise WorkflowError("Return the case to investigation or reopen it before changing these records.")
    if action == "assign":
        account, due = assignment()
        previous = case.investigator.username if case.investigator else "Unassigned"
        old_due = case.due_date
        case.investigator_id = account.id if account else None
        case.due_date = due
        log_action(case, "assignment_updated",
                   f"{previous} → {account.username if account else 'Unassigned'} · Due {old_due or '—'} → {due or '—'}", now)
    elif action == "evidence":
        add_evidence(case, now)
    elif action == "compare":
        compare(case, case_evidence(case.id), now)
    elif action == "findings":
        for field, label in (("findings", "Findings"), ("cause", "Cause"),
                             ("recommendation", "Recommended corrective action"), ("resolution", "Resolution")):
            setattr(case, field, text_value(field, label, 20))
        log_action(case, "findings_recorded", "\n".join(
            f"{label}: {getattr(case, field)}" for field, label in (
                ("findings", "Findings"), ("cause", "Cause"), ("recommendation", "Corrective action"),
                ("resolution", "Resolution"),
            )
        ), now)
    else:
        raise WorkflowError("Unknown investigation action.")
