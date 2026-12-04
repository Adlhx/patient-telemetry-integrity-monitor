# Implementation checklist

## Phase 1 · Application foundation

- [x] Flask application factory and blueprints, environment configuration, friendly HTTP error pages and FHIR error responses.
- [x] SQLAlchemy/SQLite models and Alembic migrations for the hospital catalogue, roles, accounts, sessions, transmissions, integrity events, incidents, investigations, audit records and test runs.
- [x] Repeat-safe first-admin setup with password prompts and no default credentials.
- [x] Secure password hashing, CSRF checks, server-side expiry and revocation, backend role permissions and persistent authentication audit records.
- [x] Responsive hospital interface with grouped, collapsible navigation, a permanent research banner, reusable compact summaries, tables and status indicators.
- [x] Chart.js history and transmission totals populated from stored observations and outcomes.
- [x] Working paths for the overview, hospital, monitors, FHIR, transmissions, integrity, roles and audit. Links to remaining modules are marked Planned.
- [x] Lab FHIR sender and receiver with real verification, freshness and duplicate checks, and preservation of the last verified observation.
- [x] Environment example, local and Docker instructions, and automated acceptance and regression tests.

## Later modules

- [ ] HL7 v2/MLLP sender and receiver.
- [ ] Interactive device network and live telemetry updates.
- [ ] Monitor viewing heartbeats, control leases and access administration.
- [ ] Incident management, investigations, evidence and quarantine review.
- [ ] Tamper simulation controls, automated scenario interface and results analytics.
- [ ] CSV/PDF reports, configuration UI and methodology pages.
