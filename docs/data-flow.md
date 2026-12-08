# Telemetry and investigation data flow

```mermaid
flowchart LR
  sample["Seeded synthetic sample"] --> sign["Assign sender, message ID, timestamp and sequence; sign"]
  sign --> path{"Controlled scenario?"}
  path -->|"Normal delivery"| receiver["MLLP or FHIR receiver"]
  path -->|"Fixture sent to keyless process"| fixture["Fixed transformation"]
  fixture -->|"Dropped"| hold["Gateway-only evidence"]
  fixture -->|"Returned fixture"| receiver
  receiver --> check{"Profile, sender, HMAC, freshness and replay checks"}
  check -->|"Verified"| accepted[("Accepted observation store")]
  check -->|"Rejected"| rejected[("Transmission, integrity and security records")]
  accepted --> clinical["Synthetic clinical dashboard"]
  rejected --> quarantine["Quarantine and investigation"]
  quarantine --> review["Evidence, findings and independent review"]
  hold --> results["Experiment results and reports"]
  rejected --> results
  accepted --> results
  review --> results
```

The packet signature detects changes to authenticated content. Field-level differences come from retained trusted and received fixtures. A rejected packet may have an unverified sender claim. The clinical dashboard still reads the last verified value and its age; updating a quarantine annotation cannot populate the accepted store.

## Secondary data path

```mermaid
flowchart LR
  publish["Original published BIDMC CSV"] --> upload["Authenticated upload"]
  upload --> check["Validate schema and published checksum"]
  check --> source[("Original bytes and source rows")]
  source --> replay["Monitor playback using source offsets"]
  replay --> display["Existing monitor and overview"]
  source --> envelope["New transmission ID, timestamp and HMAC"]
  envelope --> receiver["Existing HL7 or FHIR receiver"]
  receiver --> decision["Verify envelope and compare retained source row"]
  decision --> evidence[("Accepted observations or security and quarantine evidence")]
```
