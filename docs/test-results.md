# Recorded test results

**Run date:** 4 December 2026. **Environment:** macOS arm64, Python 3.13.1, Docker Desktop and Linux arm64 containers from the local images. These are results from the disposable synthetic lab.

## Host regression and security suite

```text
$ .venv/bin/python -m pytest -q
59 passed in 14.49s
```

| Area | Observed result |
| --- | --- |
| Protocol interoperability | Real loopback HL7 and FHIR listeners accepted equivalent synthetic observations. |
| Authentication, integrity and replay | Modified observations and metadata, missing and invalid HMAC and replay fixtures received the expected rejection. Invalid frames, malformed profiles and stale messages were handled as errors. |
| Authorisation, session expiry and leases | Tests denied unauthorised access, expired or revoked sessions, conflicting controllers and duplicate command side effects. |
| Incident and investigator workflow | Tests covered automatic event classification, assignment, reassignment, evidence, independent approval, closure and reopening. |
| Quarantine enforcement | Tests confirmed that an annotation could not promote rejected telemetry and that the last verified reading stayed visible until another authenticated delivery. |
| Experiment and exports | All 12 scenarios ran on both protocols. Tests verified measurement records, distinct transport failures, PDF and CSV downloads and audit-chain discrepancy detection. |
| Deployment-specific application checks | Tests confirmed management-only ingress behaviour and independent scheduling by each of the three shards. |

## Compose integration and persistence

```text
$ ./scripts/test-compose.sh
PASS: all eight services reached healthy status without a build or pull
PASS: internal networks, keyless gateway, and localhost-only dashboard
PASS: normal, changed, missing HMAC, invalid HMAC and replay over both protocols through Compose
PASS: authenticated dashboard, 28 recorded attempts, and PDF/CSV exports through Compose
PASS: each simulator generated persisted readings and both receivers persisted decisions
PASS: observations, login and experiment exports survive full Compose teardown and startup
```

The standing receivers returned ACK AA and HTTP 201 for legitimate messages. Modified, missing-HMAC and invalid-HMAC fixtures returned ACK AR and HTTP 401. Replays returned ACK AE and HTTP 409. The authenticated dashboard experiment recorded 28 attempts, including six verified observations and two controlled drops. The script checked SQLite integrity and foreign keys, restarted the stack against the same volume, signed in again and downloaded the preserved experiment CSV.

The Compose run used `--no-build --pull never` after the two images had been built. It inspected actual network flags, port bindings, gateway mounts and the gateway environment. The test did not disable the host's Internet connection or perform a browser visual review, external penetration test, production load test or clinical evaluation.
