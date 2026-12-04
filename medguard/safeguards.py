import hashlib
import json

from flask import abort, request

from .models import AuditRecord, CommandReceipt, db
from .transmission import canonical_id


def justification() -> str:
    value = " ".join(request.form.get("justification", "").split())
    if not 12 <= len(value) <= 500:
        raise ValueError("Enter a justification of 12–500 characters.")
    return value


def command(login_digest: str, namespace: str, fields: dict):
    command_id = request.form.get("command_id", "")
    try:
        canonical_id(command_id)
    except (ValueError, TypeError):
        abort(400, "A valid command identifier is required.")
    fingerprint = hashlib.sha256(json.dumps([namespace, fields], sort_keys=True).encode()).hexdigest()
    previous = db.session.get(CommandReceipt, (login_digest, command_id))
    if previous:
        if previous.fingerprint != fingerprint:
            abort(409, "This command identifier was already used for another operation.")
        return previous, True
    return CommandReceipt(login_digest=login_digest, command_id=command_id, fingerprint=fingerprint), False


def audit(action, actor_id, now, **details):
    db.session.add(AuditRecord(action=action, actor_id=actor_id, occurred_at=now, details=details or None))
