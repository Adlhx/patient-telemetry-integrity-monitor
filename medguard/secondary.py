"""BIDMC provenance and the persisted replay adapter."""
import csv
import hashlib
import io
import math
import re
from pathlib import Path

from flask import current_app

from .models import DatasetObservation, DatasetReplay, GeneratedReading, SecondaryDataset, db

TYPE = "BIDMC PPG and Respiration Dataset"
VERSION = "1.0.0"
URL = "https://physionet.org/content/bidmc/1.0.0/"
MAX_UPLOAD = 256 * 1024
FIELDS = ("heart_rate", "pulse_rate", "respiratory_rate", "spo2")
HEADER = ("time[s]", "hr", "pulse", "resp", "spo2")
SOURCE_URL = "urn:medguard:bidmc-source"


def published_checksums():
    entries = Path(__file__).with_name("bidmc-sha256.txt").read_text().splitlines()
    return {line.split()[-1].split("/")[-1]: line.split()[0] for line in entries}


def parse_recording(filename, raw):
    if not re.fullmatch(r"bidmc_(?:0[1-9]|[1-4][0-9]|5[0-3])_Numerics\.csv", filename):
        raise ValueError("Choose one original bidmc_XX_Numerics.csv file.")
    if len(raw) > MAX_UPLOAD:
        raise ValueError("The recording exceeds the 256 KiB upload limit.")
    checksum = hashlib.sha256(raw).hexdigest()
    usable = []
    count = 0
    previous_offset = -1
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        header = tuple("".join(field.casefold().split()) for field in next(reader, []))
        if header != HEADER:
            raise ValueError("Expected columns: Time [s], HR, PULSE, RESP, SpO2.")
        for row in reader:
            if not row or not any(cell.strip() for cell in row):
                continue
            count += 1
            if len(row) != len(HEADER):
                continue
            try:
                offset = float(row[0])
                if not math.isfinite(offset) or not 0 <= offset <= 86400 or offset <= previous_offset:
                    continue
                previous_offset = offset
                values = {}
                for key, cell in zip(FIELDS, row[1:], strict=True):
                    value = cell.strip()
                    if value.casefold() in {"", "nan"}:
                        continue
                    number = float(value)
                    if not math.isfinite(number) or number < 0 or (key == "spo2" and number > 100):
                        raise ValueError
                    values[key] = number
                if values:
                    usable.append(DatasetObservation(row_number=count, offset=offset, values=values))
            except ValueError:
                continue
    except (UnicodeError, csv.Error) as error:
        raise ValueError("The upload is not a valid UTF-8 numerical CSV.") from error
    if checksum != current_app.config.get("BIDMC_CHECKSUMS", published_checksums()).get(filename):
        raise ValueError("Checksum differs from PhysioNet's published original. Download the file again.")
    if not usable:
        raise ValueError("No usable observations were found.")
    return checksum, count, usable


def rows_for(replay, start=None):
    query = db.select(DatasetObservation).filter_by(dataset_id=replay.dataset_id)
    if start is not None:
        query = query.where(DatasetObservation.row_number >= start)
    return query.order_by(DatasetObservation.row_number)


def current_row(replay):
    if replay.current_row is not None:
        return db.session.scalar(rows_for(replay, replay.current_row).limit(1))
    return db.session.scalar(rows_for(replay, replay.first_row).limit(1))


def advance(device, replay, now):
    start = replay.first_row if replay.current_row is None else replay.current_row + 1
    row = db.session.scalar(rows_for(replay, start).limit(1))
    if row is None and replay.loop:
        row = db.session.scalar(rows_for(replay, replay.first_row).limit(1))
    if row is None:
        device.state, replay.due_at = "completed", None
        return
    db.session.add(GeneratedReading(device_code=device.code, patient_code=device.patient_code, run=device.run,
                                    sample_index=device.sample_index, generated_at=int(now),
                                    values=row.values, source_row_id=row.id))
    device.sample_index += 1
    replay.current_row = row.row_number
    replay.replayed += 1
    following = db.session.scalar(rows_for(replay, row.row_number + 1).limit(1))
    if following:
        replay.due_at = now + (following.offset - row.offset) / replay.speed
    elif replay.loop:
        replay.due_at = now + 1 / replay.speed
    else:
        device.state, replay.due_at = "completed", None


def replay_details(replay):
    remaining = db.session.scalar(db.select(db.func.count(DatasetObservation.id)).where(
        DatasetObservation.dataset_id == replay.dataset_id,
        DatasetObservation.row_number >= replay.first_row if replay.current_row is None
        else DatasetObservation.row_number > replay.current_row,
    ))
    total = db.session.scalar(db.select(db.func.count(DatasetObservation.id)).where(
        DatasetObservation.dataset_id == replay.dataset_id, DatasetObservation.row_number >= replay.first_row,
    ))
    row = current_row(replay) if replay.current_row is not None else None
    return {"recording": replay.dataset.filename, "row": replay.current_row,
            "offset": row.offset if row else None, "remaining": remaining, "speed": replay.speed,
            "protocol": replay.protocol, "progress": round(100 * (total - remaining) / total) if total else 0}


def reference(row):
    dataset = db.session.get(SecondaryDataset, row.dataset_id)
    return {"checksum": dataset.checksum, "row": row.row_number, "offset": row.offset}


def verified_source(sender, source, values):
    if not isinstance(source, dict) or set(source) != {"checksum", "row", "offset"} or type(source["row"]) is not int:
        raise ValueError("Invalid secondary provenance")
    replay = db.session.get(DatasetReplay, sender)
    if not replay or replay.dataset.archived_at is not None or replay.dataset.checksum != source["checksum"]:
        raise ValueError("Secondary dataset does not match the assigned recording")
    row = db.session.scalar(db.select(DatasetObservation).filter_by(
        dataset_id=replay.dataset_id, row_number=source["row"],
    ))
    if (not row or row.offset != source["offset"] or row.values != values
            or any(type(value) not in {int, float} for value in values.values())):
        raise ValueError("The observed values do not match the retained secondary row")
    return row.id
