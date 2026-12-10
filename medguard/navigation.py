from dataclasses import dataclass

from flask import g, request, url_for

from .catalogue import ROLES

SECURITY = tuple(role for role in ROLES if role != "clinical-viewer")
MANAGEMENT = ("administrator",)
AUDIT = ("administrator", "security-analyst", "investigator", "auditor")
LAB = ("administrator", "lab-operator")


@dataclass(frozen=True)
class Page:
    title: str
    endpoint: str = "views.planned"
    roles: tuple[str, ...] = ()


GROUPS = {
    "Monitoring": {
        "overview": Page("Overview", "views.overview"),
        "hospital": Page("Virtual hospital", "views.hospital"),
        "monitors": Page("Synthetic monitors", "views.monitors"),
        "network": Page("Device network", "network.view"),
        "live": Page("Live telemetry"),
    },
    "Integrations": {
        "fhir": Page("FHIR R4", "views.fhir"),
        "hl7": Page("HL7 v2 / MLLP", "views.hl7"),
        "transmissions": Page("Transmission Monitor", "views.transmissions", SECURITY),
        "integrity": Page("Integrity verification", "views.integrity", SECURITY),
    },
    "Security": {
        "incidents": Page("Security incidents", "cases.events", AUDIT),
        "investigations": Page("Investigation centre", "cases.index", AUDIT),
        "quarantine": Page("Quarantined messages", "quarantine.index", AUDIT),
        "user-access": Page("User Access", "access.dashboard", AUDIT),
        "access-history": Page("Access History", "access.history", AUDIT),
        "sessions": Page("Monitor access and sessions", "monitors.access", AUDIT),
        "roles": Page("Roles and permissions", "views.roles", MANAGEMENT),
        "continuity": Page("Audit continuity", "analytics.continuity", AUDIT),
        "audit": Page("Audit log", "views.audit", AUDIT),
    },
    "Research": {
        "datasets": Page("Secondary Dataset Management", "datasets.index", LAB),
        "tamper": Page("Tamper simulation lab", "tamper.lab", LAB),
        "scenarios": Page("Automated test scenarios", "experiments.index", SECURITY),
        "analytics": Page("Results and analytics", "analytics.index", SECURITY),
        "reports": Page("PDF and CSV reports", "reports.index", SECURITY),
        "configuration": Page("System configuration", roles=MANAGEMENT),
        "methodology": Page("Research methodology"),
    },
}
PLANNED = {
    slug: page for pages in GROUPS.values() for slug, page in pages.items()
    if page.endpoint == "views.planned"
}


def navigation_context() -> dict:
    groups = []
    if getattr(g, "account", None) is None:
        return {"navigation": groups}
    for label, pages in GROUPS.items():
        if label == "Research":
            continue
        links = []
        for slug, page in pages.items():
            if page.roles and g.account.role not in page.roles:
                continue
            params = {"slug": slug} if slug in PLANNED else {}
            active = request.endpoint == page.endpoint and (
                not params or (request.view_args or {}).get("slug") == slug
            )
            links.append((page.title, url_for(page.endpoint, **params), active, bool(params)))
        if links:
            groups.append((label, links))
    return {"navigation": groups}
