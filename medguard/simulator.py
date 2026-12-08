import hashlib
from signal import SIGTERM, signal
from threading import Event
from time import time

import click
from flask import current_app
from flask.cli import with_appcontext
from sqlalchemy import text
from sqlalchemy.dialects.sqlite import insert

from .models import DatasetReplay, GeneratedReading, ServicePulse, VirtualDevice, db

METRICS = {
    "heart_rate": ("Heart rate", "bpm", 62, 92, 1),
    "spo2": ("SpO₂", "%", 95, 100, 1),
    "systolic": ("Systolic BP", "mmHg", 108, 132, 1),
    "diastolic": ("Diastolic BP", "mmHg", 65, 86, 1),
    "temperature": ("Temperature", "°C", 361, 378, 10),
    "respiratory_rate": ("Respiratory rate", "breaths/min", 12, 22, 1),
}


def synthetic_values(seed: int, index: int) -> dict:
    digest = hashlib.sha256(f"{seed}:{index}".encode()).digest()
    values = {}
    for position, (key, (_, _, low, high, scale)) in enumerate(METRICS.items()):
        value = low + digest[position] % (high - low + 1)
        values[key] = value if scale == 1 else value / scale
    return values


def begin_write() -> None:
    # SQLite serializes the check and mutation across web workers and the simulator.
    db.session.execute(text("BEGIN IMMEDIATE"))


def generate(device: VirtualDevice, now: int) -> GeneratedReading:
    sample = GeneratedReading(
        device_code=device.code, patient_code=device.patient_code, run=device.run,
        sample_index=device.sample_index, generated_at=now, values=synthetic_values(device.seed, device.sample_index),
    )
    db.session.add(sample)
    device.sample_index += 1
    return sample


def mark_service(name: str, stamp: int) -> None:
    statement = insert(ServicePulse).values(name=name, observed_at=stamp)
    db.session.execute(statement.on_conflict_do_update(
        index_elements=[ServicePulse.name], set_={"observed_at": stamp},
    ))


def tick(now: float, shard: int | None = None) -> int:
    from .monitor_access import expire_sessions
    from .secondary import advance

    try:
        begin_write()
        stamp = int(now)
        expire_sessions(stamp)
        mark_service("monitor-worker" if shard is None else f"monitor-worker-{shard}", stamp)
        if shard is not None:
            mark_service("monitor-worker", stamp)
        due = [] if current_app.config["RESEARCH_MODE"] else db.session.scalars(db.select(VirtualDevice).where(
            VirtualDevice.archived.is_(False), VirtualDevice.state == "running", VirtualDevice.next_sample_at <= stamp,
            VirtualDevice.code.not_in(db.select(DatasetReplay.device_code)),
        )).all()
        if shard is not None:
            due = [device for device in due if sum(device.code.encode("ascii")) % 3 == shard]
        for device in due:
            generate(device, stamp)
            device.next_sample_at = stamp + device.interval_seconds
        replays = db.session.execute(db.select(DatasetReplay, VirtualDevice).join(VirtualDevice).where(
            VirtualDevice.archived.is_(False), VirtualDevice.state == "running", DatasetReplay.due_at <= now,
        )).all()
        owned = [(replay, device) for replay, device in replays
                 if shard is None or sum(device.code.encode("ascii")) % 3 == shard]
        for replay, device in owned:
            advance(device, replay, now)
        db.session.commit()
        return len(due) + len(owned)
    except Exception:
        db.session.rollback()
        raise


@click.command("monitor-worker")
@click.option("--once", is_flag=True, help="Process due monitors once and exit.")
@click.option("--shard", type=click.IntRange(0, 2), help="Own one of three stable monitor partitions.")
@with_appcontext
def monitor_worker(once: bool, shard: int | None) -> None:
    """Generate scheduled readings and expire monitor sessions."""
    stopped = Event()
    signal(SIGTERM, lambda *_: stopped.set())
    while not stopped.is_set():
        count = tick(time(), shard)
        if once:
            click.echo(f"Generated {count} reading(s).")
            return
        stopped.wait(0.25 if current_app.config["RESEARCH_MODE"] else 1)
