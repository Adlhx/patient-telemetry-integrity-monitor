from time import time

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .auth import check_csrf, require_account
from .investigation import WRITERS, fixture_comparison
from .models import IntegrityEvent, QuarantineNote, SecurityEvent, Transmission, db
from .navigation import AUDIT
from .safeguards import audit
from .simulator import begin_write
from .transmission import OUTCOMES

quarantine = Blueprint("quarantine", __name__)


@quarantine.get("/quarantine")
@require_account(*AUDIT)
def index():
    protocol = request.args.get("protocol", "")
    reason = request.args.get("reason", "")
    query = db.select(IntegrityEvent).join(Transmission).where(Transmission.outcome != "verified")
    if protocol:
        query = query.where(Transmission.protocol == protocol)
    if reason:
        query = query.where(IntegrityEvent.reason == reason)
    page = db.paginate(query.order_by(IntegrityEvent.id.desc()), per_page=25, max_per_page=25)
    return render_template("quarantine.html", page=page, outcomes=OUTCOMES,
                           selected={"protocol": protocol, "reason": reason})


def quarantined(event_id):
    return db.one_or_404(db.select(IntegrityEvent).join(Transmission)
                        .where(IntegrityEvent.id == event_id, Transmission.outcome != "verified"))


@quarantine.get("/quarantine/<int:event_id>")
@require_account(*AUDIT)
def detail(event_id):
    event = quarantined(event_id)
    security = db.session.scalar(db.select(SecurityEvent).filter_by(transmission_id=event.transmission_id))
    notes = db.session.scalars(db.select(QuarantineNote).filter_by(event_id=event.id)
                               .order_by(QuarantineNote.id.desc())).all()
    return render_template("quarantine_detail.html", event=event, notes=notes, security=security,
                           comparison=fixture_comparison(security) if security else None,
                           reason=OUTCOMES[event.reason], can_annotate=g.account.role in WRITERS)


@quarantine.post("/quarantine/<int:event_id>/notes")
@require_account(*WRITERS)
def annotate(event_id):
    check_csrf()
    text = request.form.get("note", "").strip()
    if not 12 <= len(" ".join(text.split())) <= 2000 or len(text) > 2000:
        abort(400)
    begin_write()
    event = quarantined(event_id)
    now = int(time())
    db.session.add(QuarantineNote(event_id=event.id, actor_id=g.account.id, text=text, recorded_at=now))
    audit("quarantine.annotation_added", g.account.id, now, event_id=event.id)
    db.session.commit()
    flash("Annotation saved.")
    return redirect(url_for("quarantine.detail", event_id=event.id), code=303)


@quarantine.get("/modules/quarantine")
@require_account(*AUDIT)
def legacy():
    return redirect(url_for("quarantine.index"))
