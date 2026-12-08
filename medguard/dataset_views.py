from time import time

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .auth import check_csrf, require_account
from .models import AuditRecord, DatasetObservation, DatasetReplay, SecondaryDataset, SyntheticPatient, VirtualDevice, Ward, db
from .monitor_access import live_lease
from .navigation import LAB
from .safeguards import audit
from .secondary import MAX_UPLOAD, TYPE, URL, VERSION, parse_recording, rows_for
from .simulator import begin_write

datasets = Blueprint("datasets", __name__)


@datasets.get("/datasets")
@require_account(*LAB)
def index():
    items = db.session.scalars(db.select(SecondaryDataset).order_by(SecondaryDataset.id.desc())).all()
    monitors = db.session.execute(db.select(VirtualDevice, Ward.name)
        .join_from(VirtualDevice, SyntheticPatient).join_from(SyntheticPatient, Ward)
        .where(VirtualDevice.archived.is_(False)).order_by(VirtualDevice.code)).all()
    selected_id = request.args.get("dataset", type=int)
    selected = db.session.get(SecondaryDataset, selected_id) if selected_id is not None else None
    assignments = {}
    for replay in db.session.scalars(db.select(DatasetReplay)):
        assignments.setdefault(replay.dataset_id, []).append(replay.device_code)
    preview = list(db.session.scalars(rows_for(DatasetReplay(dataset_id=selected.id)).limit(10))) if selected else []
    rejected = db.session.scalars(db.select(AuditRecord).filter_by(action="dataset.upload_rejected")
                                  .order_by(AuditRecord.id.desc()).limit(10)).all()
    return render_template("datasets.html", datasets=items, monitors=monitors, assignments=assignments, rejected=rejected,
                           selected=selected, preview=preview, research_mode=current_app.config["RESEARCH_MODE"], title=TYPE, version=VERSION, source=URL)


def message(text, *, error=False, dataset=None):
    flash(text, "error" if error else "success")
    return redirect(url_for("datasets.index", dataset=dataset), code=303)


@datasets.post("/datasets/upload")
@require_account(*LAB)
def upload():
    request.max_content_length = MAX_UPLOAD + 8192
    check_csrf()
    file = request.files.get("recording")
    if not file or request.form.get("type") != "bidmc":
        return message("Choose a BIDMC numerical CSV.", error=True)
    try:
        raw = file.stream.read(MAX_UPLOAD + 1)
        checksum, count, observations = parse_recording(file.filename, raw)
    except ValueError as error:
        audit("dataset.upload_rejected", g.account.id, int(time()), reason=str(error))
        db.session.commit()
        return message(str(error), error=True)
    begin_write()
    now = int(time())
    previous = db.session.scalar(db.select(SecondaryDataset).filter_by(checksum=checksum))
    if previous:
        if previous.archived_at is not None:
            previous.archived_at = None
            audit("dataset.restored", g.account.id, now, dataset=previous.id)
            db.session.commit()
        return message("This recording is already stored. No duplicate rows were imported.", dataset=previous.id)
    item = SecondaryDataset(filename=file.filename, checksum=checksum, size=len(raw), raw=raw,
                            uploaded_at=now, uploader_id=g.account.id, row_count=count,
                            valid_count=len(observations), invalid_count=count-len(observations))
    db.session.add(item)
    db.session.flush()
    for row in observations:
        row.dataset_id = item.id
    db.session.add_all(observations)
    audit("dataset.imported", g.account.id, now, dataset=item.id, checksum=checksum)
    db.session.commit()
    return message("Validated and imported the original recording.", dataset=item.id)


@datasets.post("/datasets/<int:dataset_id>/assign")
@require_account(*LAB)
def assign(dataset_id):
    check_csrf()
    begin_write()
    now = int(time())
    dataset = db.get_or_404(SecondaryDataset, dataset_id)
    device = db.session.get(VirtualDevice, request.form.get("monitor", ""))
    speed = request.form.get("speed", type=float)
    first = request.form.get("row", 1, type=int)
    offset = request.form.get("offset", type=float)
    protocol = request.form.get("protocol")
    if (dataset.archived_at is not None or not device or device.archived or speed not in {0.25, 0.5, 1, 2, 4}
            or first is None or first < 1 or protocol not in {"FHIR", "HL7"}):
        abort(400)
    if device.state in {"running", "paused"} or live_lease(device.code, now):
        return message("Stop the monitor and release its control lease before changing its source.", error=True, dataset=dataset_id)
    replay = db.session.get(DatasetReplay, device.code)
    if replay is None:
        replay = DatasetReplay(device_code=device.code)
        db.session.add(replay)
    replay.dataset_id, replay.first_row = dataset_id, first
    with db.session.no_autoflush:
        query = rows_for(replay, first)
        if offset is not None:
            query = query.where(DatasetObservation.offset >= offset)
        row = db.session.scalar(query.limit(1))
    if row is None:
        return message("No usable observation at or after that starting point.", error=True, dataset=dataset_id)
    replay.first_row = row.row_number
    replay.speed, replay.protocol = speed, protocol
    replay.loop = request.form.get("loop") == "yes"
    replay.current_row, replay.due_at, replay.replayed = None, None, 0
    device.state, device.next_sample_at = "stopped", None
    device.run += 1
    device.sample_index = 0
    audit("dataset.assigned", g.account.id, now, dataset=dataset_id, monitor=device.code, row=row.row_number,
          speed=speed, protocol=protocol, loop=replay.loop)
    db.session.commit()
    return message(f"Assigned to {device.code}. Open its monitor page and start playback.", dataset=dataset_id)


@datasets.post("/datasets/<int:dataset_id>/remove")
@require_account("administrator")
def remove(dataset_id):
    check_csrf()
    if request.form.get("confirm") != "yes":
        abort(400)
    begin_write()
    now = int(time())
    dataset = db.get_or_404(SecondaryDataset, dataset_id)
    assigned = list(db.session.scalars(db.select(DatasetReplay).filter_by(dataset_id=dataset_id)))
    for replay in assigned:
        monitor = db.session.get(VirtualDevice, replay.device_code)
        if monitor.state in {"running", "paused"} or live_lease(monitor.code, now):
            return message("Stop assigned monitors and release their control leases before removal.", error=True, dataset=dataset_id)
    for replay in assigned:
        monitor = db.session.get(VirtualDevice, replay.device_code)
        monitor.run += 1
        monitor.sample_index = 0
        monitor.state, monitor.next_sample_at = "stopped", None
        db.session.delete(replay)
    dataset.archived_at = now
    audit("dataset.archived", g.account.id, now, dataset=dataset_id)
    db.session.commit()
    return message("Recording removed from playback. Original evidence remains retained.")


@datasets.post("/datasets/legacy")
@require_account(*LAB)
def legacy():
    check_csrf()
    if current_app.config["RESEARCH_MODE"]:
        abort(403)
    begin_write()
    now = int(time())
    device = db.get_or_404(VirtualDevice, request.form.get("monitor", ""))
    if device.archived:
        abort(404)
    if device.state in {"running", "paused"} or live_lease(device.code, now):
        return message("Stop the monitor and release its control lease before switching sources.", error=True)
    replay = db.session.get(DatasetReplay, device.code)
    if replay:
        db.session.delete(replay)
        device.run += 1
        device.sample_index = 0
    device.state = "stopped"
    audit("dataset.legacy_selected", g.account.id, now, monitor=device.code)
    db.session.commit()
    return message("Existing Legacy Simulator selected.")
