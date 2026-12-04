from hashlib import sha256
from json import dumps

from sqlalchemy import event, select, update

from .models import AuditHead, AuditRecord, db

GENESIS = "0" * 64


def entry_digest(position, previous, actor_id, action, occurred_at, details):
    encoded = dumps(["medguard-audit-v1", position, previous, actor_id, action, occurred_at, details],
                    ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


@event.listens_for(AuditRecord, "before_insert")
def chain_insert(_mapper, connection, entry):
    table = AuditHead.__table__
    # Reserve the next position and hold SQLite's writer lock in the audit entry's transaction.
    position, previous = connection.execute(update(table).where(table.c.id == 1)
        .values(position=table.c.position + 1).returning(table.c.position, table.c.digest)).one()
    digest = entry_digest(position, previous, entry.actor_id, entry.action, entry.occurred_at, entry.details)
    entry.chain_index, entry.previous_hash, entry.entry_hash = position, previous, digest
    connection.execute(update(table).where(table.c.id == 1).values(digest=digest))


def verify_chain():
    # Use one read transaction so concurrent appends cannot split the visible records and head.
    with db.engine.connect() as connection:
        connection.exec_driver_sql("BEGIN")
        head = connection.execute(select(AuditHead.position, AuditHead.digest).where(AuditHead.id == 1)).one_or_none()
        if head is None:
            return {"valid": False, "checked": 0, "first_error": "Missing audit head", "head": None}
        entries = connection.execute(select(AuditRecord.__table__).order_by(AuditRecord.chain_index))
        previous, count = GENESIS, 0
        try:
            for entry in entries:
                count += 1
                expected = entry_digest(count, previous, entry.actor_id, entry.action, entry.occurred_at, entry.details)
                if (entry.chain_index, entry.previous_hash, entry.entry_hash) != (count, previous, expected):
                    return {"valid": False, "checked": count - 1, "first_error": f"Audit record #{entry.id}", "head": head.digest}
                previous = expected
        except (ValueError, TypeError):
            return {"valid": False, "checked": count, "first_error": "Malformed audit data", "head": head.digest}
        valid = (head.position, head.digest) == (count, previous)
        return {"valid": valid, "checked": count, "first_error": None if valid else "Recorded audit head", "head": head.digest}
