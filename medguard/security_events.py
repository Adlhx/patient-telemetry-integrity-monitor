from .models import SecurityEvent, SimulationRun, db


CLASSIFICATIONS = {
    "auth.login_denied": "Application sign-in denied",
    "signature": "Message authentication failed",
    "credentials": "Sender credentials rejected",
    "replay": "Duplicate or out-of-order message",
    "stale": "Message outside freshness window",
    "invalid": "Malformed message or unsupported profile",
}


def record_transmission_event(transmission):
    fixture = db.session.get(SimulationRun, transmission.simulation_id) if transmission.simulation_id else None
    db.session.add(SecurityEvent(
        classification=transmission.outcome, detected_at=transmission.received_at, protocol=transmission.protocol,
        device_code=transmission.sender or (fixture.device_code if fixture else None),
        source=transmission.source, transmission_id=transmission.id,
    ))


def record_denied_login(audit, source: str | None) -> None:
    db.session.flush()
    db.session.add(SecurityEvent(classification="auth.login_denied", detected_at=audit.occurred_at,
                                 protocol="AUTH", source=source, audit_id=audit.id))
