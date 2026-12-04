"""Exercise the localhost management interface within the disposable Compose test project."""
import csv
import io
import os
import re
import sys
from http.cookiejar import CookieJar
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, ProxyHandler, build_opener

BASE = f"http://127.0.0.1:{os.environ['MEDGUARD_DASHBOARD_PORT']}"
client = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))


def request(path, fields=None):
    body = urlencode(fields, doseq=True).encode() if fields is not None else None
    with client.open(BASE + path, body, timeout=30) as response:
        return response.url.removeprefix(BASE), response.read()


def field(page, name):
    return re.search(fr'name="{name}" value="([^"]+)"', page.decode())[1]


def main():
    _, page = request("/login")
    address, _ = request("/login", {
        "csrf": field(page, "csrf"), "username": "compose-test-admin",
        "password": os.environ["MEDGUARD_TEST_PASSWORD"],
    })
    assert address == "/"
    if "--restart" in sys.argv:
        _, csv_bytes = request("/reports/experiments.csv?experiment=1")
        assert len(list(csv.DictReader(io.StringIO(csv_bytes.decode())))) == 28
        return
    _, page = request("/experiments")
    address, page = request("/experiments", {
        "csrf": field(page, "csrf"), "command_id": field(page, "command_id"), "device": "SIM-MON-01",
        "iterations": 1, "seed": 404, "protocol": ["HL7", "FHIR"],
        "scenario": ["normal", "heart-rate", "spo2", "device", "timestamp", "corrupt", "missing-hmac",
                     "invalid-hmac", "replay", "delay", "drop", "reorder"],
    })
    assert address == "/experiments/1" and b"Completed" in page
    _, csv_bytes = request("/reports/experiments.csv?experiment=1")
    records = list(csv.DictReader(io.StringIO(csv_bytes.decode())))
    assert len(records) == 28
    assert sum(record["Observed"] == "verified" for record in records) == 6
    assert sum(record["Observed"] == "dropped" for record in records) == 2
    assert all(record["Transport"] in {"acknowledged", "dropped"} for record in records)
    assert request("/reports/experiments.pdf?experiment=1")[1].startswith(b"%PDF-")
    assert b"Investigation centre" in request("/security-events")[1]
    assert b"Entries checked" in request("/audit/continuity")[1]
    print("PASS: authenticated dashboard, 28 recorded attempts, and PDF/CSV exports through Compose")


if __name__ == "__main__":
    main()
