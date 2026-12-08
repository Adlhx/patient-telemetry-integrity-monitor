"""Process only the trusted lab's signed fixtures. No application imports or network I/O."""

import json
import sys

SCENARIOS = {
    "normal": "Normal transmission",
    "heart-rate": "Modified heart rate",
    "spo2": "Modified SpO₂",
    "device": "Modified device identifier",
    "timestamp": "Modified timestamp",
    "corrupt": "Corrupted payload",
    "missing-hmac": "Missing HMAC",
    "invalid-hmac": "Invalid HMAC",
    "replay": "Replay attempt",
    "delay": "Delayed transmission",
    "drop": "Dropped message",
    "reorder": "Reordered messages",
}


def delivered(protocol, signal, scenario):
    if scenario in {"normal", "delay", "drop", "replay", "reorder"}:
        return signal
    if protocol == "FHIR":
        headers = dict(signal["headers"])
        resource = json.loads(signal["body"])
        if scenario in {"heart-rate", "spo2"}:
            code = "8867-4" if scenario == "heart-rate" else "59408-5"
            component = next((item for item in resource["component"]
                              if item["code"]["coding"][0]["code"] == code), None)
            if component is None:
                raise ValueError("The selected reading is missing from the source row.")
            quantity = component["valueQuantity"]
            quantity["value"] += 12 if scenario == "heart-rate" else -4
        elif scenario == "device":
            headers["X-MedGuard-Sender"] = "SIM-MON-TAMPERED"
            resource["device"]["reference"] = "Device/SIM-MON-TAMPERED"
        elif scenario == "timestamp":
            headers["X-MedGuard-Time"] = str(int(headers["X-MedGuard-Time"]) + 60)
        elif scenario == "missing-hmac":
            del headers["X-MedGuard-Signature"]
        elif scenario == "invalid-hmac":
            headers["X-MedGuard-Signature"] = "0" * 64
        body = '{"resourceType":' if scenario == "corrupt" else json.dumps(resource, ensure_ascii=True)
        return {"headers": headers, "body": body}
    segments = signal["body"].split("\r")
    if scenario in {"heart-rate", "spo2"}:
        code = "8867-4" if scenario == "heart-rate" else "59408-5"
        index = next((i for i, segment in enumerate(segments) if f"|NM|{code}^^LN|" in segment), None)
        if index is None:
            raise ValueError("The selected reading is missing from the source row.")
        row = segments[index].split("|")
        row[5] = str(float(row[5]) + (12 if scenario == "heart-rate" else -4))
        segments[index] = "|".join(row)
    elif scenario == "device":
        row = segments[0].split("|")
        row[2] = "SIM-MON-TAMPERED"
        segments[0] = "|".join(row)
    elif scenario == "corrupt":
        return {"body": "incomplete synthetic ORU\r"}
    else:
        row = segments[-2].split("|")
        if scenario == "timestamp":
            row[3] = str(int(row[3]) + 60)
        elif scenario == "missing-hmac":
            row[-1] = ""
        elif scenario == "invalid-hmac":
            row[-1] = "0" * 64
        segments[-2] = "|".join(row)
    return {"body": "\r".join(segments)}


def transform(fixture):
    protocol, scenario, signals = fixture["protocol"], fixture["scenario"], fixture["signals"]
    if protocol not in {"FHIR", "HL7"} or scenario not in SCENARIOS or not isinstance(signals, list):
        raise ValueError("Unsupported fixture")
    if len(signals) != (2 if scenario == "reorder" else 1):
        raise ValueError("Unexpected number of fixtures")
    if scenario == "reorder":
        return [(1, signals[1]), (0, signals[0])]
    if scenario == "replay":
        return [(0, signals[0]), (0, signals[0])]
    return [(0, delivered(protocol, signals[0], scenario))]


def main():
    fixture = json.loads(sys.stdin.buffer.read(32768))
    json.dump(transform(fixture), sys.stdout)


def deny_side_effects(event, _arguments):
    if event != "builtins.id":
        raise PermissionError(f"Fixture gateway does not permit audited operation {event}")


if __name__ == "__main__":
    sys.addaudithook(deny_side_effects)
    main()
