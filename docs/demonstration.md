# University demonstration guide

Suggested duration: six to eight minutes. The sequence uses synthetic data only.

| Time | Show | Explain |
| --- | --- | --- |
| 0:00–0:45 | Architecture and network diagrams, plus `docker compose ps` | Eight separate processes, one localhost dashboard, internal healthcare and fixture networks and one SQLite volume. |
| 0:45–2:00 | **Device network**, then **Transmission Monitor** | Demonstrate one verified delivery and one controlled integrity failure for each protocol. Point out recorded decision and last verified value. |
| 2:00–3:15 | **Automated test scenarios**, using **SIM-MON-01**, both protocols and seed 404 | Show expected versus observed results, drops versus integrity decisions and measured local latency. |
| 3:15–5:00 | **Security incidents**, investigation case and quarantine | Preserve fixture evidence, compare original and received data, show the reviewer role and evidence requirements, and explain closure. |
| 5:00–6:30 | **Audit continuity**, analytics and experiment PDF/CSV | Explain the local-anchor limitation and download the results actually recorded during the session. |

Before the presentation, build the images online once, configure secrets and use the [installation guide](installation.md) to create an administrator and independent reviewer. For a visible automatic demonstration on a fresh volume, set `MEDGUARD_DEMO=1` before startup. It starts the three demonstration monitors once per volume. Use **Start** on the corresponding monitor page if the device was subsequently stopped.

The following on-demand demonstration also works with automatic sending disabled:

```sh
docker compose exec telemetry-sender python -m medguard.compose_lab demo
```

The command sends the normal, modified, missing-HMAC, invalid-HMAC and replay fixtures to both standing receivers. Show the live response codes and observed report. If a check fails, show the failure and consult **Transmission Monitor** rather than substituting expected output.
