import csv
import io
import json
from datetime import UTC, datetime
from html import escape

from flask import Blueprint, abort, g, make_response, render_template, request
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import LongTable, PageBreak, Paragraph, SimpleDocTemplate, TableStyle

from .access_views import history_query
from .analytics import protocol_statistics
from .audit_chain import verify_chain
from .auth import require_account
from .experiments import experiment_attempts, metrics
from .fixture_gateway import SCENARIOS
from .investigation import STATES
from .models import (
    Account, AuditRecord, CaseActivity, DatasetObservation, Experiment, InvestigationCase, LoginSession, SecurityEvent, Transmission, db,
)
from .navigation import AUDIT, SECURITY
from .security_events import CLASSIFICATIONS
from .secondary import URL as BIDMC_URL, VERSION as BIDMC_VERSION
from .transmission import OUTCOMES

reports = Blueprint("reports", __name__)
DATASETS = {
    "experiments": "Experiment results", "transmissions": "Transmission activity",
    "incidents": "Security incidents", "cases": "Investigation case history",
    "access": "User access records", "verification": "Verification results", "audit": "Audit events",
}
RESTRICTED = {"incidents", "cases", "access", "audit"}
DISCLAIMER = "RESEARCH SIMULATION - SYNTHETIC OR PUBLISHED SECONDARY DATA - NOT FOR CLINICAL USE"


def utc(value):
    return datetime.fromtimestamp(value, UTC).isoformat(timespec="seconds") if value is not None else None


def export_rows(dataset, attempts):
    if dataset == "experiments":
        return (
            ("Experiment", "Iteration", "Scenario", "Protocol", "Monitor", "Expected", "Transport", "Observed",
             "Message ID", "Response", "Receiver microseconds", "Round-trip microseconds", "Original", "Transmitted", "Received", "Published source"),
            [(run.experiment_id, run.iteration, SCENARIOS[run.scenario], run.protocol, run.device_code,
              item["expected"], item["transport"], item["outcome"], item["original"]["message_id"], item["response"],
              item["verification_us"], item["end_to_end_us"], item["original"], item["transmitted"], item["received"],
              BIDMC_URL if item["original"].get("source") else None)
             for run, item in attempts],
        )
    if dataset in {"transmissions", "verification"}:
        entries = db.session.scalars(db.select(Transmission).order_by(Transmission.id)).all()
        headers = ("Transmission", "Received UTC", "Protocol", "Message ID", "Authenticated sender",
                   "Verification", "Receiver microseconds", "Source", "Destination", "Response")
        if dataset == "verification":
            headers = headers[:7]
        sources = {item.id: item for item in db.session.scalars(db.select(DatasetObservation).where(
            DatasetObservation.id.in_({entry.source_row_id for entry in entries if entry.source_row_id is not None})
        ))}
        results = []
        for entry in entries:
            row = sources.get(entry.source_row_id)
            primary = (entry.id, utc(entry.received_at), entry.protocol, entry.message_id, entry.sender,
                       OUTCOMES[entry.outcome], entry.processing_us, entry.source, entry.destination, entry.response_summary)
            results.append(primary[:len(headers)] + (
                (row.dataset_id, row.row_number, row.offset, BIDMC_VERSION, BIDMC_URL) if row else (None,) * 5
            ))
        return headers + ("Dataset ID", "Source row", "Source offset seconds", "Dataset version", "Published source"), results
    if dataset == "incidents":
        return ("Event", "Detected UTC", "Classification", "Device", "Protocol", "Transmission"), [
            (entry.id, utc(entry.detected_at), CLASSIFICATIONS[entry.classification], entry.device_code,
             entry.protocol, entry.transmission_id)
            for entry in db.session.scalars(db.select(SecurityEvent).order_by(SecurityEvent.id))
        ]
    if dataset == "cases":
        entries = db.session.execute(db.select(CaseActivity, InvestigationCase)
            .join(InvestigationCase).order_by(CaseActivity.id)).all()
        return ("Case", "Time UTC", "Actor", "Action", "Details", "Current status"), [
            (case.reference, utc(entry.occurred_at), entry.actor.username, entry.action, entry.text, STATES[case.status])
            for entry, case in entries
        ]
    if dataset == "access":
        activity = history_query()
        entries = db.session.execute(db.select(activity).order_by(activity.c.stamp, activity.c.record_id)).all()
        active = db.session.execute(db.select(LoginSession, Account).join(Account).order_by(LoginSession.started_at)).all()
        return ("Category", "Time UTC", "Account", "Action", "Device", "Details"), [
            (entry.category, utc(entry.stamp), entry.username, entry.action, entry.device, entry.details)
            for entry in entries
        ] + [
            ("session snapshot", utc(record.last_activity_at), account.username, "session", None,
             {"role": account.role, "started_at": utc(record.started_at), "expires_at": utc(record.expires_at)})
            for record, account in active
        ]
    return ("Position", "Time UTC", "Actor", "Action", "Details", "Previous hash", "Entry hash"), [
        (entry.chain_index, utc(entry.occurred_at), entry.actor.username if entry.actor else None,
         entry.action, entry.details, entry.previous_hash, entry.entry_hash)
        for entry in db.session.scalars(db.select(AuditRecord).order_by(AuditRecord.chain_index))
    ]


def display(value):
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def csv_value(value):
    rendered = display(value)
    if rendered.lstrip().startswith(("=", "+", "-", "@")) or rendered.startswith(("\r", "\n", "\t")):
        return "'" + rendered
    return rendered


PDF_CHARACTERS = str.maketrans({"₂": "2", "–": "-", "—": "-", "‑": "-"})


def pdf_text(value):
    return escape(display(value).translate(PDF_CHARACTERS))


def pdf_field(header, value):
    if header not in {"Original", "Transmitted", "Received"} or not isinstance(value, dict):
        return pdf_text(value)
    metadata = " · ".join(f"{label} {value[key]}" for key, label in (
        ("device", "Device"), ("patient", "Patient"), ("timestamp", "Timestamp"), ("sequence", "Sequence"),
        ("HMAC", "Authentication"),
    ) if key in value)
    readings = value.get("values", {})
    vitals = ", ".join(f"{label} {readings[key]}" for key, label in (
        ("heart_rate", "HR"), ("spo2", "SpO2"), ("systolic", "SBP"), ("diastolic", "DBP"),
        ("temperature", "Temperature"), ("respiratory_rate", "RR"),
    ) if key in readings)
    return pdf_text(" | ".join(item for item in (metadata, vitals, value.get("payload")) if item))


def make_pdf(dataset, headers, rows, experiment, attempts):
    buffer = io.BytesIO()
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="Record", parent=styles["BodyText"], fontSize=8.5, leading=12,
                              textColor=colors.HexColor("#243447")))
    styles["Heading2"].textColor = colors.HexColor("#00685e")
    styles["Title"].textColor = colors.HexColor("#142a42")
    title = DATASETS[dataset]
    doc = SimpleDocTemplate(buffer, title=f"MedGuard Telemetry - {title}", topMargin=42, bottomMargin=47)
    story = [Paragraph("MedGuard Telemetry", styles["Title"]), Paragraph(title, styles["Heading2"])]
    counts = metrics(attempts)
    groups = {protocol: metrics([row for row in attempts if row[0].protocol == protocol]) for protocol in ("HL7", "FHIR")}
    statistics = protocol_statistics()
    case_total = db.session.scalar(db.select(db.func.count()).select_from(InvestigationCase))
    protocol_summary = " ".join(
        f"{code}: {count} receiver records, {verified} verified, {count - verified} rejected."
        for code, count, verified, _, _ in statistics
    ) or "No protocol activity recorded."
    scenario_names = experiment.scenarios if experiment else list(dict.fromkeys(run.scenario for run, _ in attempts))
    case_findings = db.session.execute(db.select(InvestigationCase.reference, InvestigationCase.findings)
        .where(InvestigationCase.findings.is_not(None)).order_by(InvestigationCase.id.desc()).limit(3)).all()
    sections = [
        ("Report details and project scope", f"Generated {utc(int(datetime.now(UTC).timestamp()))} for {g.account.username}. "
         f"Dataset: {title}. {len(rows)} detail records. This report evaluates authenticated lab telemetry."),
        ("Virtual lab architecture", "Synthetic monitor and isolated fixture gateway to loopback MLLP or HTTP receiver, "
         "then SQLite verification, clinical view and investigation records."),
        ("Test configuration", f"Experiment #{experiment.id}; monitor {experiment.device_code}; seed {experiment.seed}; "
         f"{experiment.iterations} iterations per scenario and protocol; status {experiment.status}."
         if experiment else "Scope covers stored records across runs. Per-run settings are available in Experiment results."),
        ("Test scenarios and synthetic datasets", ", ".join(SCENARIOS[key] for key in scenario_names) +
         ". Observations use seeded synthetic fixtures or imported BIDMC numerics with fictional monitor and patient identifiers."
         if scenario_names else "No experimental fixtures recorded in scope."),
        ("Expected and observed results",
         f"{counts['transmissions']} socket send attempts; {counts['accepted_legitimate']} legitimate accepted; "
         f"{counts['detected']} altered detected; {counts['missed']} missed; {counts['false_rejections']} false rejections; "
         f"{counts['replay_detections']} replay detections; {counts['dropped']} controlled drops; "
         f"{counts['transport_failures']} transport failures."
         if attempts else "No experimental decisions recorded in scope."),
        ("HL7/FHIR comparison", " ".join(
            f"{code}: {value['transmissions']} sends, detection rate "
            f"{value['detection_rate'] if value['detection_rate'] is not None else 'unavailable'}"
            f"{'%' if value['detection_rate'] is not None else ''}; false rejection rate "
            f"{value['false_rejection_rate'] if value['false_rejection_rate'] is not None else 'unavailable'}"
            f"{'%' if value['false_rejection_rate'] is not None else ''}."
            for code, value in groups.items() if value["attempts"]
        ) or protocol_summary),
        ("Incident findings", f"{case_total} investigation cases stored. " + (
            "Latest documented findings: " + " ".join(f"{reference}: {findings[:350]}" for reference, findings in case_findings)
            if case_findings else "No investigation findings recorded."
        ) if g.account.role in AUDIT else "Incident and investigation findings require audit access."),
        ("Verification performance", " ".join(
            f"{code}: receiver mean {value['verification_ms'] if value['verification_ms'] is not None else 'unavailable'} ms; "
            f"end-to-end mean {value['round_trip_ms'] if value['round_trip_ms'] is not None else 'unavailable'} ms."
            for code, value in groups.items() if value["attempts"]
        ) or " ".join(f"{code}: mean receiver processing {avg / 1000:.3f} ms, {measured} measured."
                      for code, _, _, avg, measured in statistics if avg is not None)
          or "No measured latency in scope."),
        ("Limitations", "Loopback timings apply to this test host. Delay advances the verifier clock. "
         "Rates use receiver decisions and exclude deliveries with no decision. Hash chaining detects discrepancies "
         "against the stored head. A privileged writer could rewrite the chain and the head."),
        ("Synthetic-data and research disclaimer", DISCLAIMER),
    ]
    secondary = any(attempt["original"].get("source") for _, attempt in attempts)
    if secondary or (headers[-1] == "Published source" and any(row[-1] for row in rows)):
        story.append(Paragraph(pdf_text(
            "Published source: Pimentel, Johnson, Charlton and Clifton (2018), BIDMC PPG and Respiration Dataset "
            "v1.0.0, PhysioNet, DOI 10.13026/C2208R, Open Data Commons Attribution License v1.0."
        ), styles["Record"]))
    if dataset == "audit":
        chain = verify_chain()
        story.append(Paragraph(escape(
            f"Continuity: {'verified' if chain['valid'] else 'failed'}; checked {chain['checked']} entries. Head: {chain['head']}"
        ), styles["Record"]))
    for number, (heading, text) in enumerate(sections, 1):
        story.extend((Paragraph(f"{number}. {heading}", styles["Heading2"]), Paragraph(pdf_text(text), styles["BodyText"])))
    if rows:
        story.extend((PageBreak(), Paragraph("Evidence records", styles["Heading2"])))
        details = [[Paragraph(header, styles["Record"]) for header in (headers[0], "Stored fields")]]
        for row in rows:
            content = "<br/>".join(
                f"<b>{escape(header)}:</b> {pdf_field(header, value)}" for header, value in zip(headers[1:], row[1:], strict=True)
                if value is not None
            )
            details.append([Paragraph(pdf_text(row[0]), styles["Record"]), Paragraph(content or "-", styles["Record"])])
        table = LongTable(details, colWidths=[80, doc.width - 80], repeatRows=1, splitInRow=1 if dataset in {"cases", "access", "audit"} else 0)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dceae9")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f5f8")]),
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        story.append(table)

    def footer(canvas, document):
        canvas.setFillColor(colors.HexColor("#405467"))
        canvas.setFont("Helvetica", 8)
        canvas.drawString(document.leftMargin, 26, DISCLAIMER)
        canvas.drawRightString(document.pagesize[0] - document.rightMargin, 26, str(document.page))

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


@reports.get("/reports")
@require_account(*SECURITY)
def index():
    return render_template("reports.html", datasets={
        code: label for code, label in DATASETS.items() if code not in RESTRICTED or g.account.role in AUDIT
    })


@reports.get("/reports/<dataset>.<format>")
@require_account(*SECURITY)
def download(dataset, format):
    if dataset not in DATASETS or format not in {"pdf", "csv"}:
        abort(404)
    if dataset in RESTRICTED and g.account.role not in AUDIT:
        abort(403)
    selected = request.args.get("experiment", type=int)
    experiment = db.get_or_404(Experiment, selected) if selected is not None and dataset == "experiments" else None
    attempts = experiment_attempts(experiment.id if experiment else None) if dataset == "experiments" or format == "pdf" else []
    headers, rows = export_rows(dataset, attempts)
    if format == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(headers)
        writer.writerows([csv_value(item) for item in row] for row in rows)
        response = make_response(buffer.getvalue())
        response.mimetype = "text/csv"
    else:
        response = make_response(make_pdf(dataset, headers, rows, experiment, attempts))
        response.mimetype = "application/pdf"
    extra = f"-{experiment.id}" if experiment else ""
    response.headers["Content-Disposition"] = f'attachment; filename="medguard-{dataset}{extra}.{format}"'
    return response
