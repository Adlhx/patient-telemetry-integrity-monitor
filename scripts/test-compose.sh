#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "$0")/.."
project="medguard-test-$(date +%s)-$$"
export MEDGUARD_SESSION_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export MEDGUARD_HMAC_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export MEDGUARD_DASHBOARD_PORT="${MEDGUARD_TEST_PORT:-18088}"
export MEDGUARD_DEMO=1
export MEDGUARD_RESEARCH_MODE=0
export MEDGUARD_TEST_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
compose=(docker compose -p "$project")
cleanup() {
    "${compose[@]}" down --volumes >/dev/null
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

"${compose[@]}" up --no-build --pull never --wait --wait-timeout 90
"${compose[@]}" ps
echo "PASS: all eight services reached healthy status without a build or pull"

for network in healthcare fixture; do
    test "$(docker network inspect "${project}_${network}" --format '{{.Internal}}')" = true
done
gateway="$("${compose[@]}" ps -q tamper-gateway)"
test "$(docker inspect "$gateway" --format '{{len .Mounts}}')" = 0
test "$(docker inspect "$gateway" --format '{{.HostConfig.ReadonlyRootfs}}')" = true
"${compose[@]}" exec -T tamper-gateway python -c     'import os; assert not any(name.startswith("MEDGUARD_") for name in os.environ)'
for service in monitor-simulator-1 monitor-simulator-2 monitor-simulator-3 telemetry-sender tamper-gateway mllp-receiver fhir-receiver; do
    container="$("${compose[@]}" ps -q "$service")"
    test "$(docker inspect "$container" --format '{{len .HostConfig.PortBindings}}')" = 0
done
test "$("${compose[@]}" port medguard 8000)" = "127.0.0.1:$MEDGUARD_DASHBOARD_PORT"
python3 - <<'PY'
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

base = f"http://127.0.0.1:{os.environ['MEDGUARD_DASHBOARD_PORT']}"
assert urlopen(base + "/health", timeout=5).status == 200
assert urlopen(base + "/login", timeout=5).status == 200
try:
    urlopen(Request(base + "/fhir/r4/Observation", data=b"{}"), timeout=5)
except HTTPError as error:
    assert error.code == 404, error.code
else:
    raise AssertionError("Dashboard unexpectedly exposes receiver ingress")
PY
echo "PASS: internal networks, keyless gateway, and localhost-only dashboard"

"${compose[@]}" exec -T telemetry-sender python -m medguard.compose_lab demo
echo "PASS: normal, changed, missing HMAC, invalid HMAC and replay over both protocols through Compose"
printf '%s\n%s\n' "$MEDGUARD_TEST_PASSWORD" "$MEDGUARD_TEST_PASSWORD" |
    "${compose[@]}" exec -T medguard flask --app medguard setup --username compose-test-admin
python3 scripts/check-compose-dashboard.py

verify_database() {
    "${compose[@]}" exec -T medguard python - <<'PY'
import sqlite3

db = sqlite3.connect("file:/lab/instance/medguard.sqlite?mode=ro", uri=True)
for device in ("SIM-MON-04", "SIM-MON-05", "SIM-MON-06"):
    assert db.execute("SELECT count(*) FROM generated_reading WHERE device_code=?", (device,)).fetchone()[0] >= 2
for protocol in ("HL7", "FHIR"):
    for result in ("verified", "signature", "replay"):
        assert db.execute("SELECT count(*) FROM transmission WHERE protocol=? AND outcome=?",
                          (protocol, result)).fetchone()[0] > 0
assert db.execute("SELECT count(*) FROM integrity_event").fetchone()[0] >= 24
assert db.execute("SELECT count(*) FROM verified_observation").fetchone()[0] >= 6
assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
assert db.execute("PRAGMA foreign_key_check").fetchall() == []
PY
}

# Allow the three real worker intervals to advance after their initial demo samples.
for attempt in {1..15}; do
    if verify_database >/dev/null 2>&1; then
        break
    fi
    sleep 1
done
verify_database
echo "PASS: each simulator generated persisted readings and both receivers persisted decisions"
"${compose[@]}" down
"${compose[@]}" up --no-build --pull never --wait --wait-timeout 90
verify_database
python3 scripts/check-compose-dashboard.py --restart
echo "PASS: observations, login and experiment exports survive full Compose teardown and startup"
