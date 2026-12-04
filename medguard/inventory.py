import re
from dataclasses import dataclass
from time import time

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from sqlalchemy.exc import IntegrityError

from .auth import check_csrf, require_account
from .models import SyntheticPatient, VirtualDevice, Ward, db
from .monitor_access import event, expire_sessions, live_lease
from .navigation import MANAGEMENT
from .safeguards import audit, justification
from .simulator import begin_write

inventory = Blueprint("inventory", __name__)


@dataclass(frozen=True)
class Kind:
    model: type
    label: str
    prefix: str


KINDS = {
    "ward": Kind(Ward, "Ward", "SIM-WARD-"),
    "patient": Kind(SyntheticPatient, "Fictional patient", "SIM-PT-"),
    "device": Kind(VirtualDevice, "Virtual monitor", "SIM-MON-"),
}


@inventory.route("/inventory/<kind>/<code>", methods=["GET", "POST"])
@require_account(*MANAGEMENT)
def edit(kind, code):
    spec = KINDS.get(kind)
    if not spec:
        abort(404)
    adding = code == "new"
    if request.method == "POST":
        check_csrf()
        begin_write()
    item = None if adding else db.session.get(spec.model, code)
    if not adding and (item is None or getattr(item, "archived", False)):
        abort(404)
    if request.method == "POST":
        action = request.form.get("action")
        if action not in {"save", "delete"} or (adding and action != "save"):
            abort(400)
        now = int(time())
        before = None
        reason = None
        try:
            if kind == "device" and not adding:
                expire_sessions(now)
                if live_lease(item.code, now) or item.state == "running":
                    raise ValueError("Stop the monitor and release its control lease before changing inventory.")
            if action == "delete":
                if request.form.get("confirm") != "yes":
                    raise ValueError("Confirm the removal before continuing.")
                reason = justification()
                if kind == "device":
                    item.archived = True
                    item.state, item.next_sample_at = "stopped", None
                else:
                    db.session.delete(item)
            else:
                if adding:
                    code_input = request.form.get("code", "").strip().upper()
                    if len(code_input) > 32 or not re.fullmatch(spec.prefix + r"[A-Z0-9-]+", code_input):
                        raise ValueError(f"Use a fictional identifier starting with {spec.prefix}.")
                    item = spec.model(code=code_input)
                    db.session.add(item)
                if kind == "ward":
                    name = request.form.get("name", "").strip()
                    if not 1 <= len(name) <= 80:
                        raise ValueError("Enter a ward name of up to 80 characters.")
                    item.name = name
                elif kind == "patient":
                    ward_code = request.form.get("ward_code", "")
                    with db.session.no_autoflush:
                        ward = db.session.get(Ward, ward_code)
                    if not ward:
                        raise ValueError("Choose an existing ward.")
                    item.ward_code = ward_code
                else:
                    patient_code = request.form.get("patient_code", "")
                    # A new object has required columns that are still being validated.
                    with db.session.no_autoflush:
                        patient = db.session.get(SyntheticPatient, patient_code)
                    if not patient:
                        raise ValueError("Choose an existing fictional patient.")
                    interval = request.form.get("interval_seconds", type=int)
                    seed = request.form.get("seed", type=int)
                    if interval is None or not 1 <= interval <= 300 or seed is None or not 0 <= seed <= 2**31 - 1:
                        raise ValueError("Use a 1–300 second interval and a seed between 0 and 2147483647.")
                    if not adding:
                        reason = justification()
                        before = {"patient": item.patient_code, "interval": item.interval_seconds, "seed": item.seed}
                    if not adding and (item.patient_code != patient_code or item.seed != seed):
                        item.run += 1
                        item.sample_index = 0
                    item.patient_code, item.interval_seconds, item.seed = patient_code, interval, seed
            operation = "created" if adding else "removed" if action == "delete" else "updated"
            audit(f"inventory.{kind}.{operation}", g.account.id, now, target=item.code, justification=reason)
            if kind == "device":
                event(item, g.account.id, "configuration", f"monitor_{operation}", now, {
                    "before": before, "justification": reason,
                    "after": {"patient": item.patient_code, "interval": item.interval_seconds, "seed": item.seed},
                })
            db.session.commit()
        except (ValueError, IntegrityError) as error:
            db.session.rollback()
            detail = str(error) if isinstance(error, ValueError) else "The identifier already exists or the record is still linked to other inventory."
            flash(detail, "error")
            return redirect(url_for("inventory.edit", kind=kind, code=code), code=303)
        flash(f"{spec.label} {operation}.")
        return redirect(url_for("views.hospital"), code=303)

    return render_template("inventory_edit.html", kind=kind, spec=spec, item=item,
                           wards=db.session.scalars(db.select(Ward).order_by(Ward.name)).all(),
                           patients=db.session.scalars(db.select(SyntheticPatient).order_by(SyntheticPatient.code)).all())
