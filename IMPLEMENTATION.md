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

## Phase 2 · Virtual hospital and monitor access

- [x] ICU, Emergency Department, General Ward and High Dependency Unit with seeded fictional patients and independent monitors.
- [x] Administrator inventory creation, editing and removal, with monitor archives and protected linked records.
- [x] Reproducible six-vital generation, configurable intervals and a dedicated scheduling worker.
- [x] Start, pause, stop, send once and reset, with shared FHIR integrity verification for explicit transmissions.
- [x] Monitor detail page with readings, history, connection state, active viewers and controller, and recent user actions.
- [x] Authenticated tab heartbeats, exclusive database-backed control leases, administrator revocation and expiry, and filterable access history.
- [x] Tests for scheduler independence, inventory changes, concurrency, expiry and signed delivery.

## Phase 3 · Dual protocol transmission

- [x] Local HL7 v2.5.1 ORU sender and MLLP receiver with correlated positive and negative acknowledgements.
- [x] FHIR R4 six-vital submission and authenticated retrieval, preserving Phase 1 and 2 message support.
- [x] Documented exact-byte and canonical-JSON signing conventions with device-bound keys, freshness checks and cross-protocol replay protection.
- [x] Live Transmission Monitor with source, destination, protocol, duration, decision and request/response summaries.
- [x] Socket-level HTTP and MLLP tests covering accepted, altered, unauthenticated, stale and replayed submissions.

## Phase 4 · Device network and tamper simulation

- [x] Interactive topology with ward, device and service nodes, heartbeat and delivery evidence, and per-node details.
- [x] Authenticated viewers, controllers, session activity and configuration changes on monitor nodes.
- [x] Isolated fixture gateway with twelve fixed scenarios for each protocol.
- [x] Retained trusted, transmitted and received data with receiver outcomes and separate drop accounting.
- [x] Automated coverage for every scenario on both protocols, topology evidence and permissions.

## Phase 5 · Security incidents and investigations

- [x] Automatic technical security event classification and historical backfill.
- [x] Multi-event case creation, assignment, deadlines, comments, notes and filtering.
- [x] Evidence preservation, original/received comparison, and milestone-derived progress.
- [x] Review, closure, reopening and independent approval with a complete actor timeline.
- [x] Tests for case workflow, role restrictions, evidence provenance and migration.

## Phase 6 · User access and quarantined messages

- [x] Session dashboard with roles, expiry, authenticated viewer/controller activity, and administrator revocation.
- [x] Unified access history with denied actions, changes and simulation activity.
- [x] Confirmation, audit justification and duplicate-command prevention for sensitive operations.
- [x] Investigator annotations on quarantined deliveries and preserved last-verified readings.
- [x] Automated permission, session, command and quarantine tests.

## Phase 7 · Experiments, analytics and evidence exports

- [x] Repeatable seeded scenarios over real loopback HL7 and FHIR receivers.
- [x] Persisted experiment configuration, per-delivery results, integrity and transport rates, and measured latency.
- [x] Protocol comparison, transmission history, incident trends, case progress and verification analytics.
- [x] Transactional SHA-256 audit chain, legacy backfill and continuity verification.
- [x] Role-checked PDF and CSV exports for all seven evidence datasets.

## Phase 8 · Offline deployment and university submission

- [x] Eight separate Compose services with internal healthcare and fixture networks and a localhost-only management port.
- [x] Keyless gateway image, dependency health checks, durable SQLite storage and ordered shutdown.
- [x] Optional automatic synthetic demo and command-driven normal, tampered, unauthenticated and replay examples.
- [x] Installation, user, architectural, security, test and presentation guidance linked from the README.

## Optional future work

- [ ] Dedicated live telemetry stream.
- [ ] Configuration UI and methodology pages.
