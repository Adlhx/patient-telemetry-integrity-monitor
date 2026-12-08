import hashlib
import hmac
import re
from dataclasses import dataclass
from time import perf_counter_ns
from uuid import UUID

from flask import current_app
from sqlalchemy import func

from .models import IntegrityEvent, Transmission, VerifiedObservation, VirtualDevice, db
from .security_events import record_transmission_event

FRESHNESS_SECONDS = 120
OUTCOMES = {
    "verified": "Verified",
    "invalid": "Invalid message",
    "signature": "HMAC mismatch",
    "credentials": "Invalid sender credentials",
    "stale": "Outside freshness window",
    "replay": "Duplicate or out-of-order",
}


@dataclass
class Exchange:
    protocol: str
    request_summary: str
    source: str
    destination: str
    started: int
    message_id: str | None = None
    sent_at: int | None = None
    simulation_id: int | None = None
    claimed_sender: str | None = None
    fixture_attempt: int | None = None
    source_row_id: int | None = None


def canonical_id(value: str) -> str:
    parsed = UUID(value)
    if str(parsed) != value:
        raise ValueError("Expected a canonical UUID")
    return value


def metadata(message_id: str, stamp: str, counter: str) -> tuple[str, int, int]:
    sent_at, sequence = int(stamp), int(counter)
    if not 0 <= sent_at <= 253402300799 or not 0 < sequence <= 2**63 - 1:
        raise ValueError("Invalid transmission metadata")
    return canonical_id(message_id), sent_at, sequence


def device_key(master: str, sender: str) -> bytes:
    return hmac.digest(master.encode("utf-8"), b"medguard-device-v1\0" + sender.encode("utf-8"), hashlib.sha256)


def registered_device(sender: str) -> VirtualDevice | None:
    if not sender.startswith("SIM-MON-") or len(sender) > 32:
        return None
    device = db.session.get(VirtualDevice, sender)
    return device if device is not None and not device.archived else None


def accept(message_id: str, sender: str, sent_at: int, sequence: int, resource: dict, now: int):
    """Called with the SQLite writer lock after credential and profile checks."""
    if abs(now - sent_at) > FRESHNESS_SECONDS:
        return "stale", None
    previous = db.session.scalar(db.select(func.max(VerifiedObservation.sequence)).filter_by(sender=sender))
    if db.session.get(VerifiedObservation, message_id) or (previous is not None and sequence <= previous):
        return "replay", None
    stored = VerifiedObservation(message_id=message_id, sender=sender, sequence=sequence,
                                 sent_at=sent_at, resource=resource)
    db.session.add(stored)
    return "verified", stored


def record(exchange: Exchange, outcome: str, sender: str | None, now: int, response: str) -> None:
    transmission = Transmission(
        sender=sender, claimed_sender=exchange.claimed_sender if (
            exchange.claimed_sender and re.fullmatch(r"SIM-MON-[A-Z0-9-]{1,24}", exchange.claimed_sender)
        ) else None, received_at=now, outcome=outcome, protocol=exchange.protocol,
        message_id=exchange.message_id, sent_at=exchange.sent_at, source=exchange.source,
        destination=exchange.destination, request_summary=exchange.request_summary, response_summary=response,
        processing_us=max(0, (perf_counter_ns() - exchange.started) // 1000),
        simulation_id=exchange.simulation_id, fixture_attempt=exchange.fixture_attempt, source_row_id=exchange.source_row_id,
    )
    db.session.add(transmission)
    if outcome != "verified":
        db.session.flush()
        db.session.add(IntegrityEvent(transmission_id=transmission.id, reason=outcome, recorded_at=now))
        record_transmission_event(transmission)
    current_app.logger.info("telemetry protocol=%s outcome=%s sender=%s",
                            exchange.protocol, outcome, sender or "unidentified")
