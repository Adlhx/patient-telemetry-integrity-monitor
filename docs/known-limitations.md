# Known limitations

- Synthetic vital readings and fictional identities demonstrate application controls. The lab does not support clinical decision-making, production connectivity or a full implementation of the HL7 and FHIR standards.
- Lab HTTP and MLLP use plaintext transport. HMAC authenticates the covered message contents. It does not encrypt transport or prove who operated a device.
- SQLite is a single-host embedded store with a serialized writer. Local latency results depend on the host and cannot be generalized to deployed hospital networks.
- The delayed scenario uses a receiver clock offset. A drop has no receiver decision. Automatic demo traffic uses the newest generated sample for each demo device and can skip intermediate samples between polls.
- The audit chain has a local anchor. Someone with privileged database access can rewrite both the chain and the anchor. The chain covers application audit records, and the separately persisted monitor access history has its own evidence records.
- A sender claim in an unauthenticated packet and a nearby monitor session are contextual clues. Field-level attribution requires the trusted fixture or independently preserved copies.
- The automated experiment opens short-lived socket listeners within the security app for repeatability. The standing Compose receivers are exercised separately by the deployment test.
- Installed dependencies and Docker images are prerequisites for offline execution. Markdown diagrams use Mermaid source and can be read as source or rendered in a compatible viewer.
- No external penetration test, production load test, clinical validation or independent university assessment is represented by the submission tests.
