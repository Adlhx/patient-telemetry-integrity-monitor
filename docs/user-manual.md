# User manual

**RESEARCH SIMULATION — SYNTHETIC DATA ONLY — NOT FOR CLINICAL USE**

1. Start the lab and sign in to the localhost dashboard. An administrator can create additional users with the CLI. Clinical viewers can view synthetic monitors, lab operators can control monitors and run fixtures, analysts and investigators can handle cases, and auditors can inspect evidence and logs.
2. From **Synthetic monitors**, open a device. Press **Take control**, then **Start**, **Pause**, **Stop**, or **Send once**. A session with a live exclusive lease holds control. The page distinguishes generated values from verified values. Closing a tab allows the viewing heartbeat and lease to expire.
3. From **Tamper simulation lab**, select a monitor, protocol and scenario. Confirm the synthetic run and compare the trusted, transmitted and received fields. Drops appear as gateway-only outcomes. Open **Device network** and **Transmission Monitor** for recorded activity.
4. Open **Automated test scenarios**. Select both protocols, a synthetic monitor, the seed and iteration count, then run the experiment. For a demonstration with automatic sending enabled, choose **SIM-MON-01** to keep the experiment separate from the three automatically streamed devices.
5. In **Security incidents**, select related events and open an investigation. Assign an investigator, triage, start, preserve each relevant fixture snapshot and record the comparison. Add findings, cause, corrective action and resolution. Submit for review, sign in as a different reviewer for the independent workflow, approve, and close with justification. The timeline records who performed each action.
6. In **Quarantined messages**, inspect a rejection and add an annotation as an investigator. The last verified clinical reading persists with its age. Recovery requires the receiver to verify a fresh authenticated message.
7. Review **User Access**, **Access History** and **Audit continuity**. Administrators can revoke a session with justification. Record the audit head together with a dated export when collecting evidence.
8. On a completed experiment, use **Download PDF** and **Download CSV** for that run. **PDF and CSV reports** also exports transmission activity, incidents, investigations, user access, verification and audit data. Keep CSV alongside the PDF so the evaluator can rerun calculations using the original rows.

For the live speaking sequence and one-shot container demo command, use the [demonstration guide](demonstration.md).
