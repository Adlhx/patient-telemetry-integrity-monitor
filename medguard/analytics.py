from datetime import UTC, datetime, timedelta

from flask import Blueprint, g, render_template
from sqlalchemy import case as sql_case, func

from .audit_chain import verify_chain
from .auth import require_account
from .experiments import PROTOCOLS, experiment_attempts, metrics
from .investigation import STATES, case_evidence, progress
from .models import Experiment, InvestigationCase, SecurityEvent, Transmission, db
from .navigation import AUDIT, SECURITY
from .transmission import OUTCOMES

analytics = Blueprint("analytics", __name__)


def protocol_statistics():
    return db.session.execute(db.select(
        Transmission.protocol,
        func.count(Transmission.id),
        func.sum(sql_case((Transmission.outcome == "verified", 1), else_=0)),
        func.avg(Transmission.processing_us),
        func.count(Transmission.processing_us),
    ).group_by(Transmission.protocol).order_by(Transmission.protocol)).all()


@analytics.get("/analytics")
@require_account(*SECURITY)
def index():
    today = datetime.now(UTC).date()
    start = today - timedelta(days=13)
    day = func.date(SecurityEvent.detected_at, "unixepoch")
    daily_events = dict(db.session.execute(db.select(day, func.count(SecurityEvent.id))
        .where(day >= start.isoformat()).group_by(day)).all())
    trends = [((date := start + timedelta(days=offset)).strftime("%d %b"), daily_events.get(date.isoformat(), 0))
              for offset in range(14)]
    stats = protocol_statistics()
    latest = db.session.scalar(db.select(Experiment).order_by(Experiment.id.desc()).limit(1))
    results = experiment_attempts(latest.id) if latest else []
    comparison = {code: metrics([row for row in results if row[0].protocol == code])
                  for code in (latest.protocols if latest else PROTOCOLS)}
    rates = [(f"{code} {label}", values[key]) for code, values in comparison.items()
             for key, label in (("detection_rate", "detection"), ("false_rejection_rate", "false rejection"))
             if values[key] is not None]
    cases = []
    if g.account.role in AUDIT:
        cases = db.session.scalars(
            db.select(InvestigationCase).order_by(InvestigationCase.id.desc()).limit(20)
        ).all()
    recent = db.session.scalars(db.select(Transmission).order_by(Transmission.id.desc()).limit(15)).all()
    return render_template("analytics.html", trends=trends, stats=stats, latest=latest,
        volumes=[(code, count) for code, count, *_ in stats],
        performance=[(code, round(avg / 1000, 3)) for code, _, _, avg, _ in stats if avg is not None],
        comparison=comparison, rates=rates, show_cases=g.account.role in AUDIT,
        cases=[(case, 20 * sum(done for _, done in progress(case, case_evidence(case.id)))) for case in cases],
        recent=recent, states=STATES, outcomes=OUTCOMES, protocols=PROTOCOLS)


@analytics.get("/audit/continuity")
@require_account(*AUDIT)
def continuity():
    return render_template("audit_continuity.html", result=verify_chain())
