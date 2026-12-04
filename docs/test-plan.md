# Integration and security test plan

Run the host suite from the repository root in a Python 3.13 environment. It creates disposable SQLite files and binds temporary loopback HTTP and TCP listeners. Build the Compose images once, then run the Compose test from the same checkout. It chooses a disposable project and volume and uses port 18088 unless `MEDGUARD_TEST_PORT` is set.

```sh
python -m pytest -q
docker compose build
./scripts/test-compose.sh
```

| Test area | Exercise | Expected evidence |
| --- | --- | --- |
| Normal HL7 and FHIR | Send equivalent signed synthetic readings to actual listeners | Correlated ACK AA, HTTP 201, matching stored vital values |
| Modified data and metadata | Use the fixed fixture scenarios for heart rate, SpO₂, device ID and timestamp | Authentication fails and the accepted store stays unchanged |
| Replay, missing or invalid HMAC | Deliver a fresh message then replay it. Send fixtures without the original authenticator. | ACK AE or HTTP 409 for replay. Negative ACK or HTTP 401 for authentication failures. |
| Errant transport and malformed input | Malformed MLLP frame, corrupt profile, simulated stale message and controlled drop | Protocol error response or safe rejection. A drop has no receiver decision. |
| Authorisation and expiry | Attempt role-restricted routes without privileges and exercise server-side sessions at expiry or revocation | Access is denied and no protected write succeeds |
| Exclusive control | Race two different tabs for a lease and repeat one command ID | One lease, one conflict and a single side effect |
| Investigation lifecycle | Open a case, preserve evidence, assign or reassign, record findings, attempt self-approval, independently approve, close and reopen | Correct milestone progress, approval restrictions and audited history |
| Quarantine | Reject a telemetry message, annotate it and attempt promotion | Rejected payload cannot be promoted. Latest verified reading and its age remain visible. |
| Reporting | Run all scenarios with both protocols, export seven datasets and invoke audit continuity | Measured outcomes, valid PDF/CSV output and detection of a stored audit edit or deletion |
| Persistence | Start the full stack without build or pull, then tear down and start with the same volume | The three workers generated readings. Stored outcomes, login and the experiment remain available. |
| Isolation | Inspect network flags, keyless gateway mounts/environment and host port publishing | Both lab bridges are internal, gateway has no supplied keys or database mount, and only the dashboard publishes on loopback. |

The host suite covers application correctness and role combinations. The Compose check exercises deployment-specific boundaries, real receiver services, demonstration commands and an authenticated experiment/export workflow. Record the pass/fail output and retain the distinction between a deterministic fixture expectation and a measured result.
