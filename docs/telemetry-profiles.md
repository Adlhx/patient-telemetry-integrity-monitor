# MedGuard telemetry profiles

**RESEARCH SIMULATION — SYNTHETIC DATA ONLY — NOT FOR CLINICAL USE**

Both receivers accept only registered, unarchived synthetic monitors and their currently assigned fictional patient. They verify and persist observations using the same SQLite write transaction for the replay check, accepted observation, and event record. UTC time is Unix seconds. The freshness window is ±120 seconds. A full message ID is a lowercase, hyphenated UUID. The receiver rejects any previously accepted ID and any sequence less than or equal to the last accepted sequence for that monitor. These rules apply across both protocols, including Phase 2 Send Once. The supplied senders use the local clock's Unix nanoseconds for the sequence and a fresh UUID for each send.

The lab stores a root HMAC secret in `MEDGUARD_HMAC_KEY`. For current messages, the device key is the raw 32-byte result of `HMAC-SHA256(UTF8(root), ASCII("medguard-device-v1") || 0x00 || UTF8(sender))`. The same root is available to the trusted lab sender processes. A real deployment would need independently provisioned device credentials and an encrypted transport. HMAC authenticates incoming observations in this lab. The return ACK and HTTP response rely on local transport and request correlation.

## HL7 v2.5.1 · unsolicited vital signs over MLLP

This local profile uses the [HL7 v2.5.1 ORU R01 observation structure](https://hl7.eu/HL7v2x/v251/std251/ch07.html), with one patient, one order and six results. The profile sets processing ID to `T` for training and requires CR-terminated ASCII segments.

| Segment | Fields used by the lab |
| --- | --- |
| MSH | Sender monitor in MSH-3, UTC time in MSH-7, `ORU^R01^ORU_R01` in MSH-9, wire control ID in MSH-10, training in MSH-11 and `2.5.1` in MSH-12 |
| PID | Assigned fictional identifier in PID-3, fixed synthetic label in PID-5 |
| OBR | Local order identifier and `MG-VITALS` service code, observation time in OBR-7 |
| OBX × 6 | Numeric `NM`, LOINC or observation identifier in OBX-3, the value in OBX-5, UCUM units in OBX-6 and final status in OBX-11 |
| ZMG | Lab-specific trailer `ZMG\|1\|<uuid>\|<unix seconds>\|<sequence>\|<64 lowercase hex characters>` |

The wire control ID is the first 20 lowercase hexadecimal characters of the full UUID after removing hyphens. The ACK echoes the wire ID in MSA-2. The full UUID is stored for replay detection and display.

The exact bytes passed to HMAC are `ASCII("medguard-hl7-mllp-v1") || 0x00 || unsigned_payload`. The unsigned payload is the original ASCII byte sequence from the first `M` in MSH through the last sequence digit in ZMG. It includes each CR between segments. It excludes the separator before the signature, the signature, the final segment CR and the MLLP framing bytes. The receiver computes the expected digest over the received bytes before interpreting the numeric results and compares digests with `hmac.compare_digest`. The MSH and OBR timestamps must match the signed envelope timestamp. The ZMG trailer and signing convention are local lab extensions.

A TCP connection carries one bounded exchange. Framing is `0x0B || HL7 payload || 0x1C 0x0D`, including for the acknowledgement. The sender validates the `ACK^R01^ACK` response and MSA-2 before treating `AA` as success. A known re-delivery or non-increasing sequence receives `AE`. Invalid framing, profile, authenticity, sender or timestamp receives `AR`; a malformed input without a usable wire ID uses `UNKNOWN`. The receiver waits at most five seconds for a frame and caps its payload at 8 KiB. [MLLP transport specification](https://hl7.skyware-group.com/lib/exe/fetch.php?media=wiki%3Amllp.pdf#page=2)

## FHIR R4 · synthetic Observation

Submit a resource to `POST /fhir/r4/Observation` as `application/fhir+json`. The six-vital representation is a [base FHIR R4 Observation](https://hl7.org/fhir/R4/observation.html) with a lab panel code, the vital-signs category, final status, patient/device references, effective timestamp, and six LOINC-coded components with UCUM quantities. The lab validates the exact supported structure, identifiers, units, values and required fields. It accepts its own component profile and the compatible single heart-rate shape used in Phase 1. The lab does not apply the full generic FHIR server or a national implementation guide.

| Component | LOINC | UCUM |
| --- | --- | --- |
| Heart rate | 8867-4 | /min |
| Pulse oximetry SpO₂ | 59408-5 | % |
| Systolic pressure | 8480-6 | mm[Hg] |
| Diastolic pressure | 8462-4 | mm[Hg] |
| Temperature | 8310-5 | Cel |
| Respiratory rate | 9279-1 | /min |

Envelope headers are `X-MedGuard-Version: 2`, `X-MedGuard-Sender`, `X-MedGuard-ID`, `X-MedGuard-Time`, `X-MedGuard-Sequence`, and `X-MedGuard-Signature`. The signed JSON object has exactly the fields `protocol` (the string `medguard-fhir-r4-v2`), `sender` (string), `message_id` (string), `sent_at` (integer), `sequence` (integer), and `observation` (the complete parsed resource). Encode it using Python's `json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`, then UTF-8 encode the result, with no newline. This is the lab's canonical encoding. Duplicate keys and non-finite values are rejected. Array order is significant. Sign the bytes using the device key and send the lowercase hex SHA-256 HMAC. The receiver uses constant-time digest comparison. Phase 1 and 2 senders remain compatible with version 1, which uses the same canonicalization, the `medguard-fhir-r4-v1` domain and the root key directly for their original observation shapes.

An accepted submission returns HTTP 201 with the stored Observation, its ID and a `Location` header. Retrieve an accepted resource, including one normalized from HL7, at `GET /fhir/r4/Observation/<uuid>` with an authenticated account. Rejections use a FHIR OperationOutcome and HTTP 400 (profile or envelope), 401 (signature or sender), 409 (replay or sequence), 413 (oversize) or 422 (freshness).

## Transmission Monitor

The newest page polls every three seconds while visible. The list shows protocol, actual connection endpoints when available, sender authenticated by the lab, receive timestamp, measured processing duration and decision. Duration covers receiver handling up to the storage decision and excludes database commit and response delivery. A row opens the request and response summary and any accepted normalized observation. The UI and event records omit raw rejected messages, authentication tags, and secrets. Existing Phase 1 and 2 rows have FHIR attribution and blank connection metadata.
