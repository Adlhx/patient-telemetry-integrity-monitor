# MedGuard Telemetry

Patient Telemetry Integrity Monitoring and Security Simulation for a Coventry University research project on HL7 v2 and FHIR in a UK hospital context.

**RESEARCH SIMULATION — SYNTHETIC DATA ONLY — NOT FOR CLINICAL USE**

## Start Phase 1 locally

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

## Send a synthetic FHIR R4 reading

With the local app running, use another terminal from the repository root:

```sh
source .venv/bin/activate
python -m medguard.telemetry --monitor SIM-MON-01 --heart-rate 72
```

The sender prints HTTP 201 after the receiver stores the verified reading. Refresh the overview to see it and select a monitor to see up to 24 verified readings. The transmission log charts totals from stored events. A fresh database has an empty transmission history and no charted readings.

The receiver authenticates the device identifier, message ID, timestamp, sequence and observation using HMAC-SHA256. A rejected submission is recorded without replacing the last verified reading. The receiver checks a two-minute freshness window around its clock. Use the sender and receiver on the same lab host or keep their clocks aligned.

The request body follows the [FHIR R4 Observation structure](https://hl7.org/fhir/R4/observation.html). The local receiver accepts the lab's synthetic heart-rate format. The signing headers and deterministic encoding are MedGuard conventions, and the fictional devices share the configured lab key.

## Docker Compose

The lab uses a dedicated Docker bridge and publishes its HTTP receiver on host loopback. The database lives in the `lab-data` volume. After filling in `.env`:

```sh
docker compose up --build -d --wait
docker compose exec medguard flask --app medguard setup
```

Use the local browser and host sender as shown above.

## Verification and project layout

Phase 1 passed 13 automated tests on Python 3.13. A local HTTP smoke check verified first-run setup, sign-in, navigation, audit history and a signed FHIR delivery with HTTP 201. Alembic reported that the migrated database matches the models.

```sh
python -m pytest -q
node --check medguard/static/app.js
```

- `medguard/` contains the Flask factory, configuration, blueprints, models, CLI, templates and local Bootstrap and Chart.js assets.
- `migrations/` contains the original schema and Phase 1 upgrade.
- `tests/` covers first-run provisioning, schema upgrades, navigation, role enforcement, error handling, server-side sessions and FHIR verification.
- [Implementation checklist](IMPLEMENTATION.md) records the completed work and remaining modules.
