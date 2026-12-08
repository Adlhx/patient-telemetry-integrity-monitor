# Database ER diagram

The diagram shows the active research workflow and the principal keys. The SQLAlchemy schema and Alembic migrations are authoritative for column types, nullable fields and earlier-phase tables.

```mermaid
erDiagram
  ROLE ||--o{ ACCOUNT : grants
  ACCOUNT ||--o{ LOGIN_SESSION : authenticates
  ACCOUNT ||--o{ EXPERIMENT : runs
  ACCOUNT ||--o{ CASE_ACTIVITY : performs
  ACCOUNT o|--o{ AUDIT_RECORD : records
  ACCOUNT ||--o{ QUARANTINE_NOTE : annotates
  WARD ||--o{ SYNTHETIC_PATIENT : contains
  SYNTHETIC_PATIENT ||--o{ VIRTUAL_DEVICE : assigned
  VIRTUAL_DEVICE ||--o{ GENERATED_READING : generates
  VIRTUAL_DEVICE ||--o{ EXPERIMENT : selected
  VIRTUAL_DEVICE ||--o{ SIMULATION_RUN : supplies
  EXPERIMENT o|--o{ SIMULATION_RUN : groups
  SIMULATION_RUN o|--o{ TRANSMISSION : produces
  TRANSMISSION ||--o| INTEGRITY_EVENT : rejects
  TRANSMISSION o|--o| SECURITY_EVENT : classifies
  INTEGRITY_EVENT ||--o{ QUARANTINE_NOTE : receives
  SECURITY_EVENT ||--o{ CASE_EVENT : links
  INVESTIGATION_CASE ||--o{ CASE_EVENT : groups
  INVESTIGATION_CASE ||--o{ CASE_ACTIVITY : records
  INVESTIGATION_CASE ||--o{ CASE_EVIDENCE : preserves
  VIRTUAL_DEVICE ||--o{ MONITOR_VIEW : displays
  VIRTUAL_DEVICE ||--o| CONTROL_LEASE : controlled

  VIRTUAL_DEVICE {
    string code PK
    string patient_code FK
    string state
    int interval_seconds
  }
  LOGIN_SESSION {
    string token_digest PK
    int account_id FK
    int expires_at
  }
  TRANSMISSION {
    int id PK
    string message_id
    string protocol
    string outcome
    int simulation_id FK
  }
  VERIFIED_OBSERVATION {
    string message_id PK
    string sender
    int sequence
    json resource
  }
  INVESTIGATION_CASE {
    int id PK
    string reference UK
    string status
    int investigator_id FK
  }
  AUDIT_RECORD {
    int id PK
    int chain_index UK
    string previous_hash
    string entry_hash
  }
```

An accepted observation is correlated with a transmission using its message ID. This is a logical relationship, since a replay may create multiple transmission rows with the same ID and an unauthenticated attempt can claim an ID. The accepted store has its own uniqueness checks. `AuditHead` stores the current digest and position. `SecurityEvent` also supports sign-in failures with an audit-record link. The older `Incident`, `InvestigationStep` and `TestRun` tables exist for migration compatibility.

## Secondary data extension

```mermaid
erDiagram
  SECONDARY_DATASET ||--o{ DATASET_OBSERVATION : retains
  SECONDARY_DATASET ||--o{ DATASET_REPLAY : assigned
  VIRTUAL_DEVICE ||--o| DATASET_REPLAY : replays
  DATASET_OBSERVATION o|--o{ GENERATED_READING : displayed_as
  DATASET_OBSERVATION o|--o{ TRANSMISSION : sourced_from
```

The additive migration preserves all existing tables. A recording stores private original bytes and checksum. Its rows store offsets and present values. The per-monitor replay row stores current settings and cursor. Earlier replay activity remains available through monitor history, transmission records and the audit log.
