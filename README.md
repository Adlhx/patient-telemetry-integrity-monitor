# MedGuard Telemetry

Patient Telemetry Integrity Monitoring and Security Simulation for a Coventry University research project on HL7 v2 and FHIR in a UK hospital context.

**RESEARCH SIMULATION — SYNTHETIC DATA ONLY — NOT FOR CLINICAL USE**

## Upload published secondary data

Open **Research → Secondary Dataset Management** at [http://127.0.0.1:8000/datasets](http://127.0.0.1:8000/datasets). Choose a single original PhysioNet `bidmc_XX_Numerics.csv`, validate the upload, open the resulting recording, and assign it to an existing virtual monitor and ward. [Dataset provenance, licence and replay guide](docs/secondary-data.md)

Research mode now defaults to secondary data. To reproduce the earlier synthetic-only demonstration, set `MEDGUARD_RESEARCH_MODE=0` explicitly. Existing data and investigations remain preserved.

## Start locally

From the repository root with Python 3.13:

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
cp -n .env.example .env
python -c 'import secrets; print(secrets.token_urlsafe(48)); print(secrets.token_urlsafe(48))'
```

Put the first generated value in `MEDGUARD_SESSION_KEY` and the second in `MEDGUARD_HMAC_KEY` in `.env`. Keep the keys private. Environment variables override `.env` values.

```sh
flask --app medguard setup
flask --app medguard run --host 127.0.0.1 --port 8000
```

Setup runs the Alembic migrations, seeds the fictional catalogue and roles, then creates the first administrator. Enter a username and a password of 12–128 characters at the prompts. If an administrator already exists, setup leaves the accounts intact. There are no default credentials.

Open <http://127.0.0.1:8000> and sign in. The overview shows the current synthetic monitor catalogue. **Virtual hospital** and **Synthetic monitors** show the seeded ward, patient and device records. The sidebar labels future modules **Planned**. Its Integrations and Security groups link to the FHIR page, transmission log, integrity events, role information and audit log according to your role.

For an existing database, stop the app and back up the SQLite file before running `flask --app medguard db upgrade`. The default file is `instance/medguard.sqlite`. The Phase 1 upgrade preserves accounts, existing sessions and telemetry, and creates integrity event records from previously rejected transmissions. Use `flask --app medguard create-user analyst --role security-analyst` to add another account.

The default session lasts 30 minutes from sign-in. `MEDGUARD_SESSION_TTL` sets the duration in seconds. Sign-out revokes the server-side session. Authentication and account provisioning events are stored in the audit log. Monitor access tracking and control leases are planned.

## Run Phase 2 monitors

For local Flask runs, open a second terminal in the repository, activate the same virtual environment and run:

```sh
flask --app medguard monitor-worker
```

Compose starts the worker alongside the app. A worker generates due observations for running monitors and records expired control leases. Each monitor has its own seed, sequence position and interval of 1–300 seconds. The first reading is generated immediately when you start a monitor. While the worker is offline, scheduled generation pauses and resumes from the next due reading when it returns, without generating observations for missed intervals.

The Virtual hospital includes ICU, Emergency Department, General Ward and High Dependency Unit. It preserves the Phase 1 wards and monitors and adds one fictional patient and monitor in each new area. Administrators can add and edit wards, fictional patient identifiers and monitors. A linked ward or patient must be reassigned before it can be deleted. Removing a monitor archives it so historical records remain accessible through the logs.

Open a monitor to view its latest generated and last verified readings, graph, device and transmission states, viewers, controller, and recent actions. Administrators and lab operators can **Take control** from one tab per monitor:

- **Start** generates a sample and begins scheduled generation. **Pause** and **Stop** halt scheduling and retain the current run.
- **Send once** generates one sample and sends all six values through the same HMAC verification service used by the FHIR receiver. It leaves the scheduled state unchanged. Scheduled readings remain local generated readings.
- **Reset** stops the monitor and resets its deterministic sequence for a new run. The prior run and the last verified transmission are retained.
- **Release control** frees the lease. Administrators can **Revoke lease**. A visible monitor tab sends an authenticated heartbeat every 10 seconds. Viewing and control expire after 30 seconds without renewal. Historical page opens never count as active viewing.

Use **Monitor access and sessions** to inspect current sessions and filter historical events by ward, monitor, username, session type and UTC time. The time range applies to historical events. The active-session table reflects the time of the request.

## Send equivalent observations over HL7 and FHIR

For a local installation, start the MLLP listener in another terminal. It listens on loopback and uses the same SQLite database and HMAC key as Flask.

```sh
source .venv/bin/activate
flask --app medguard mllp-receiver
```

With Flask on port 8000, send the same generated values using both protocols:

```sh
python -m medguard.mllp --monitor SIM-MON-04 --patient SIM-PT-04 --seed 404 --index 0
python -m medguard.telemetry --panel --monitor SIM-MON-04 --patient SIM-PT-04 --seed 404 --index 0
```

The MLLP sender prints a correlated `ACK AA` and the FHIR sender prints HTTP 201. Each send creates a unique message ID. Open **Transmission Monitor** to watch both paths, filter events, and inspect request and response summaries. Verified readings are available in the monitor and from the FHIR retrieval endpoint. The original `python -m medguard.telemetry --monitor SIM-MON-01 --heart-rate 72` command remains supported.

See the [telemetry profiles](docs/telemetry-profiles.md) for segment fields, exact HMAC inputs, replay rules and response codes.

## Device network and tamper lab

Use **Device network** to inspect the ward assignments, monitors, sender, fixture gateway, receivers, verifier, dashboard and security event store. Select a node to see its connections and recent events. The view refreshes every four seconds while visible. Receiver and scheduler heartbeats indicate recent activity, and connection labels describe recorded delivery evidence. The view makes no encryption or live socket claim.

Administrators and lab operators can open **Tamper simulation lab**, choose a monitor, protocol and scenario, then confirm the run. Results show the retained original fixture, transmitted data, received data, verification decision and receiver action. A dropped fixture creates a gateway event with no receiver decision. The delay scenario advances only the verifier's clock by 121 seconds for that attempt. Replay and reorder scenarios show both delivery decisions.

The fixture gateway uses a separate isolated Python interpreter with an empty environment and a pipe-only fixture interface. Its fixed worker denies audited file and network operations after initialization. The application signs fixtures before the hand-off and retains the signing key in the sender and verifier. The lab calls the same verification functions as the real receivers through an in-process hand-off, so a fixture run does not assert an HTTP or MLLP socket exchange. Phase 3's sender commands continue to use real local HTTP and TCP.

## Security incidents and investigation centre

**Security incidents** records denied web sign-ins and rejected telemetry. The classifications distinguish failed message authentication, unregistered sender credentials, duplicate or out-of-order messages, freshness failures, and malformed messages. The Phase 5 migration also imports existing integrity events and denied sign-in audit records.

Administrators, security analysts, and investigators can select one or more events and create a case. Read-only auditors can inspect cases and evidence. Assign an investigator and due date, then triage and start the investigation. Case list filters support status, investigator, device, protocol and detected date in UTC.

A case starts at 20% and earns another 20% for each saved milestone: evidence, message comparison, findings and cause, and an approved resolution. Preserve a snapshot of each trusted lab fixture before recording the comparison. For an external transmission, attach separately retained original and received copies as UTF-8 text or small files. The application displays the provenance of investigator-supplied copies. A sign-in-only case requires a documented comparison applicability assessment. Comments and notes do not contribute to progress.

Submit findings, cause, recommended corrective action and resolution notes for approval. The default independent workflow blocks approval by the assigned investigator, submitter, or an author of the case findings. Once approved, a case moves to **Resolved** and can be closed with separate closure notes. Reopening clears current approval and closure fields while preserving the prior decisions in the timeline.

The Incident Detail page shows verification decisions, available comparison evidence, and monitor-session records within 15 minutes of related device events. A documented lab operator is identified as the operator of that fixture, and a nearby session is listed only as context for the investigator. Investigation history records successful operations and blocked workflow actions with the authenticated actor and timestamp. Evidence hashes cover the stored snapshot or text attachment.

## User access, safeguards and quarantine

**User Access** shows active or expired sign-ins, roles, start and last activity times, the expiry time, and monitors associated with each live session. Viewing and control require the existing recent heartbeat and exclusive lease. Last activity is the latest authenticated application request. Older sessions may have no recorded start or activity time. Administrators, security analysts, investigators and read-only auditors can inspect session and access history. Only administrators can revoke another sign-in. Revocation requires confirmation and a justification, ends the sign-in, and releases its monitor leases.

**Access History** combines authentication, monitor activity, denied actions, configuration, simulation, investigation and quarantine audit records. Query it by username or category. Administrators must justify changes to existing monitor inventory, destructive inventory operations, and revocation of sessions or leases. Monitor reset requires confirmation. The server deduplicates repeated monitor and lab submissions using their command identifiers, scoped to the authenticated login. Deliberate new commands get new identifiers.

**Quarantined messages** lists rejected deliveries with protocol, source, message ID, reason and UTC time. Investigators, administrators and security analysts can inspect and annotate records. Auditors have read-only access. The review page only displays stored metadata and available synthetic fixture comparisons. Recovery requires a new authenticated delivery through the receiver; the original quarantine record remains. The overview and monitor show the last verified value and its age when a newer delivery is rejected. An identifiable but unauthenticated device claim is explicitly labelled.

## Automated experiments and evidence reports

Administrators and lab operators can open **Automated test scenarios**, select a monitor, one or both protocols, 1–10 iterations per scenario and a fixed seed, then run the suite. Each pair of protocols uses the same seeded six-vital fixtures. The runner uses dedicated ephemeral IPv4 loopback listeners and the same Flask HTTP and MLLP receivers as the regular lab. The application needs permission to bind local sockets. The HTTP request stays open while the selected suite runs.

Each completed scenario, attempt, verifier decision and transport result is stored. An unconfirmed transport response interrupts the run and preserves recorded results. A controlled drop is recorded without opening a connection. The delay scenario uses a receiver-only clock offset of 121 seconds, so it exercises the actual freshness check without waiting 121 seconds on the wire. Ordered replay and reordering cases each contain one expected legitimate receipt and one expected replay or out-of-order receipt. The experiment stores accepted observations and rejected security events in the existing lab tables.

Detection rate is detected modifications divided by altered deliveries with a recorded receiver decision. The altered group includes value and metadata changes, malformed data and missing or invalid authentication. A missed modification is an altered delivery that the receiver verified. False rejection rate is rejected legitimate deliveries divided by legitimate deliveries with a recorded decision. Transport failures and controlled drops are reported separately. A dash means the metric has no qualifying denominator or measurement. Receiver latency measures processing before commit; end-to-end latency is the measured socket round trip through the receiver and back to the sender. These are measurements of this local test host.

**Results and analytics** shows protocol comparisons, recent transmissions, security events by day, case progress and verification performance. **PDF and CSV reports** exports experiments, transmissions, security incidents, investigations, user access, verification results and audit events according to the existing role permissions. An experiment's own page exports only that run. CSV includes row-level evidence and timings, and PDF includes research context, summaries and stored evidence.

**Audit continuity** verifies the SHA-256 chain of application audit records. Each entry hashes its position, previous digest, actor ID, action, UTC occurrence time and structured details. The migration chains the existing records in ID order. The audit record and local head are written in the same database transaction. Continuity against a local head is tamper-evident under ordinary access. A privileged writer could rewrite both the records and head. The chain covers application audit records; separately stored monitor history is included in access exports.

## Docker Compose submission

Build once with the dependencies available, then start from the local images. Only the management dashboard is published on the host, at `127.0.0.1:8000` by default. The experiment and sender traffic stay inside the lab.

```sh
docker compose build
docker compose up -d --no-build --pull never --wait
docker compose exec medguard flask --app medguard setup
docker compose exec telemetry-sender python -m medguard.compose_lab demo
```

Optional `MEDGUARD_DEMO=1` starts three fictional monitors on a fresh volume and enables periodic synthetic sending. The on-demand command above also works with the option off. Stop the stack with `docker compose down` to preserve stored evidence. The host-development FHIR and HL7 examples earlier in this README apply when using the host Flask and MLLP processes.

| Submission material | File |
| --- | --- |
| Installation and offline operation | [Installation guide](docs/installation.md) |
| Login, device controls, incidents and exports | [User manual](docs/user-manual.md) |
| Service boundaries and diagrams | [Architecture](docs/architecture.md), [Network](docs/network.md), [Database ER](docs/database-er.md), [Data flow](docs/data-flow.md) |
| Design and threat assessment | [Security design](docs/security-design.md), [Threat model](docs/threat-model.md), [Protocol profiles](docs/telemetry-profiles.md) |
| Verification | [Test plan](docs/test-plan.md), [Actual test results](docs/test-results.md), [Known limitations](docs/known-limitations.md) |
| Presentation | [Demonstration guide](docs/demonstration.md) |

## Verification and project layout

See the [recorded test results](docs/test-results.md) for the actual host and Compose pass/fail summaries. The host tests need temporary loopback sockets.

```sh
python -m pytest -q
node --check medguard/static/app.js
```

- `medguard/` contains the Flask factory, configuration, blueprints, models, CLI, templates and local Bootstrap and Chart.js assets.
- `migrations/` contains the original schema and Phase 1 upgrade.
- `tests/` covers first-run provisioning, schema upgrades, navigation, role enforcement, error handling, server-side sessions and FHIR verification.
- [Implementation checklist](IMPLEMENTATION.md) records the completed work and remaining modules.
