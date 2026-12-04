# Threat model summary

Scope is the synthetic endpoint, receiver, data store, fixture transformer and management workflow. The local host, Docker daemon and administrators with database-file access are trusted to operate the research lab. Key material, accepted observations, queued evidence and identity/session records are the principal assets. This is a STRIDE review without numerical risk scoring.

| STRIDE category | In-scope example | Control and verification evidence | Residual limitation |
| --- | --- | --- | --- |
| Spoofing | Sender claim changes or unauthorised sign-in | Signed sender identity, allowed device profiles, password hash and role checks | The shared lab root and host administration remain trusted. |
| Tampering | Changed vital value, timestamp or stored audit row | HMAC, field comparison using trusted fixture, audit-chain verification | A privileged writer can rewrite the local audit chain and head. |
| Repudiation | Operator disputes a configuration edit or case approval | Authenticated actions, justifications, timestamped case timeline | No external trusted timestamp or immutable archive. |
| Information disclosure | Receiver or evidence made reachable from outside the lab | Internal bridges, loopback dashboard, role checks and export boundaries | Lab protocols are plaintext. Local access can expose synthetic data and diagnostics. |
| Denial of service | Drops, stale messages, malformed frames or SQLite contention | Bounded frame/time limits, freshness checks and separate transport outcomes | No claim of load resilience or production availability. |
| Elevation of privilege | Viewer attempts to control a device or approve a case | Backend permission checks, exclusive leases, CSRF and independent approval | Workstation and Docker privileges are outside application enforcement. |

Trust boundaries are shown in the [network diagram](network.md). The [test plan](test-plan.md) links controls to repeatable tests.
