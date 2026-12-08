# Architecture diagram and deployment boundaries

```mermaid
flowchart LR
  browser["Local browser"] -->|"HTTP via 127.0.0.1"| dashboard["Flask security app"]
  sender["Telemetry sender"] <-->|"Signed synthetic fixtures in and modified fixtures out"| gateway["Controlled tamper gateway"]
  dashboard <-->|"Controlled lab and experiment fixtures"| gateway
  sender -->|"FHIR HTTP"| fhir["FHIR API receiver"]
  sender -->|"HL7 MLLP TCP"| hl7["HL7 MLLP receiver"]
  simulatorA["Monitor simulator 1"] --> db[("Persistent SQLite volume")]
  simulatorB["Monitor simulator 2"] --> db
  simulatorC["Monitor simulator 3"] --> db
  db -->|"Read-only generated data"| sender
  fhir --> db
  hl7 --> db
  dashboard <-->|"Sessions, evidence and reports"| db
```

| Separate Compose service | Actual responsibility |
| --- | --- |
| `monitor-simulator-1`, `-2`, `-3` | Three scheduler processes. Each generates readings only for its stable partition of virtual monitor IDs and publishes a heartbeat. The three demo devices map to different partitions. |
| `telemetry-sender` | Reads generated rows through a read-only mount, signs synthetic fixtures and submits to fixed internal receivers. Optional automatic sending covers the three demo devices. The explicit `demo` command runs a bounded scenario set inside this container. |
| `tamper-gateway` | Separate minimal Python image. It transforms signed fixtures for fixed scenarios and returns the response to its caller. No application keys or data volume are supplied. |
| `mllp-receiver` | Separate TCP listener for MLLP framing, acknowledgements, verification and persistence. |
| `fhir-receiver` | Separate Waitress process exposing health and FHIR ingestion inside the healthcare network. It uses the shared verifier and acceptance model. |
| `medguard` | Localhost management application. It migrates SQLite and serves the research interface, login and authenticated Observation retrieval. |

The integrity engine is shared Python code executed by both receivers. The simulated clinical dashboard, session monitoring, incident management, investigation workflow, quarantine review, audit viewer, analytics and reports are Flask modules within `medguard`. SQLite is embedded in the service processes and shared through the volume. The automated experiment runner in the dashboard starts short-lived local HTTP and MLLP listeners using the same receiver implementations. Those listeners are independent of the two standing Compose receivers and use the same storage path.

- [Network diagram](network.md)
- [Database relationships](database-er.md)
- [Data-flow diagram](data-flow.md)

## Published secondary data

The existing Flask management application validates BIDMC uploads and stores the original bytes and normalized observations in the private SQLite volume. The existing monitor workers replay assigned source rows through the same monitor history path. The normal Compose synthetic demo is enabled only with explicit legacy mode. User-triggered secondary delivery uses the shared local protocol listeners and verifiers. See the [dataset methodology](secondary-data.md) and [secondary data flow](data-flow.md#secondary-data-path).
