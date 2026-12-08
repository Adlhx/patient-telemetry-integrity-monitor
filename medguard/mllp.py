import argparse
import hmac
import os
import re
import socket
import socketserver
from signal import SIGTERM, signal
from threading import Thread
from datetime import UTC, datetime
from time import monotonic, perf_counter_ns, time, time_ns
from uuid import uuid4

import click
from dotenv import load_dotenv
from flask import Flask, current_app
from flask.cli import with_appcontext

from .models import db
from .simulator import begin_write, mark_service, synthetic_values
from .telemetry import CODE_KEYS, CODES, SECONDARY_CODES, permits_legacy, secondary_panel, standard_panel, valid_values
from .secondary import verified_source
from .transmission import Exchange, OUTCOMES, accept, device_key, metadata, record, registered_device

START = b"\x0b"
END = b"\x1c\r"
MAX_PAYLOAD = 8192
TIMEOUT = 5
DELIMITERS = "^~\\&"
ACK_CODES = {"verified": "AA", "invalid": "AR", "signature": "AR", "credentials": "AR",
             "stale": "AR", "replay": "AE"}
IDENTIFIER = re.compile(r"SIM-(?:MON|PT)-[A-Z0-9-]{1,24}")


def frame(payload: bytes) -> bytes:
    return START + payload + END


def receive_frame(connection: socket.socket) -> bytes:
    deadline = monotonic() + TIMEOUT
    buffer = bytearray()
    while len(buffer) <= MAX_PAYLOAD + 3:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("MLLP read deadline")
        connection.settimeout(remaining)
        chunk = connection.recv(4096)
        if not chunk:
            raise ValueError("Incomplete MLLP frame")
        buffer.extend(chunk)
        if buffer[:1] != START:
            raise ValueError("Missing MLLP start byte")
        end = buffer.find(END, 1)
        if end >= 0:
            if end != len(buffer) - len(END) or end - 1 > MAX_PAYLOAD:
                raise ValueError("Expected one bounded MLLP frame")
            payload = bytes(buffer[1:end])
            if not payload or START in payload or b"\x1c" in payload:
                raise ValueError("Invalid MLLP payload")
            return payload
    raise ValueError("Oversize MLLP frame")


def dtm(stamp: int) -> str:
    return datetime.fromtimestamp(stamp, UTC).strftime("%Y%m%d%H%M%S+0000")


def control_id(message_id: str) -> str:
    return message_id.replace("-", "")[:20]


def message_header(sender: str, destination: str, stamp: int, kind: str, wire_id: str) -> str:
    return "|".join(("MSH", DELIMITERS, sender, "MEDGUARD", destination, "MEDGUARD",
                     dtm(stamp), "", kind, wire_id, "T", "2.5.1"))


def unsigned_oru(sender: str, patient: str, values: dict, stamp: int, sequence: int, message_id: str, *, source=None) -> bytes:
    wire_id = control_id(message_id)
    segments = [
        message_header(sender, "MEDGUARD-RX", stamp, "ORU^R01^ORU_R01", wire_id),
        f"PID|1||{patient}^^^MEDGUARD^PI||SYNTHETIC",
        f"OBR|1||{wire_id}^MEDGUARD|MG-VITALS^Synthetic vital signs^L|||{dtm(stamp)}",
    ]
    codes = SECONDARY_CODES if source else CODES
    for index, key in enumerate((key for key in codes if key in values), 1):
        code, unit = codes[key]
        segments.append(f"OBX|{index}|NM|{code}^^LN||{values[key]}|{unit}^^UCUM|||||F")
    if source:
        segments[2] = segments[2].replace("MG-VITALS^Synthetic vital signs", "MG-BIDMC^Secondary BIDMC numerics")
        segments.append(f"ZDS|{source['checksum']}|{source['row']}|{source['offset']}")
    segments.append(f"ZMG|1|{message_id}|{stamp}|{sequence}")
    return "\r".join(segments).encode("ascii")


def mac(master: str, sender: str, unsigned: bytes) -> bytes:
    return hmac.digest(device_key(master, sender), b"medguard-hl7-mllp-v1\0" + unsigned, "sha256").hex().encode("ascii")


def encode_oru(master: str, sender: str, patient: str, values: dict, stamp: int,
               sequence: int, message_id: str, *, source=None) -> bytes:
    if not IDENTIFIER.fullmatch(sender) or not IDENTIFIER.fullmatch(patient) or (source is None and not valid_values(values)):
        raise ValueError("Expected fictional lab identifiers and six synthetic vitals")
    unsigned = unsigned_oru(sender, patient, values, stamp, sequence, message_id, source=source)
    return unsigned + b"|" + mac(master, sender, unsigned) + b"\r"


def inspect_message(payload: bytes, exchange: Exchange, now: int) -> tuple[str, str | None, str]:
    sender = None
    wire_id = "UNKNOWN"
    try:
        segments = payload.decode("ascii").split("\r")
        header = segments[0].split("|")
        if len(header) >= 3 and header[0] == "MSH":
            exchange.claimed_sender = header[2]
        if len(header) >= 10 and re.fullmatch(r"[0-9a-f]{20}", header[9]):
            wire_id = header[9]
        if not 6 <= len(segments) <= 11 or not payload.endswith(b"\r") or len(header) != 12:
            return "invalid", None, wire_id
        unsigned, supplied = payload[:-1].rsplit(b"|", 1)
        name, version, full_id, stamp, counter, _ = segments[-2].split("|")
        message_id, sent_at, sequence = metadata(full_id, stamp, counter)
        exchange.message_id = message_id
        candidate = header[2]
        key = current_app.config["HMAC_KEY"]
        if name != "ZMG" or version != "1" or not hmac.compare_digest(mac(key, candidate, unsigned), supplied):
            return "signature", None, wire_id
        device = registered_device(candidate)
        if device is None:
            return "credentials", None, wire_id
        sender = candidate
        exchange.sent_at = sent_at
        values = {}
        source = None
        observations = segments[3:-2]
        if observations and observations[-1].startswith("ZDS|"):
            _, digest, row, offset = observations.pop().split("|")
            source = {"checksum": digest, "row": int(row), "offset": float(offset)}
        for segment in observations:
            columns = segment.split("|")
            quantity = columns[5]
            code = CODE_KEYS[columns[3].split("^")[0]]
            values[code] = float(quantity) if "." in quantity or "e" in quantity.lower() else int(quantity)
        if source:
            exchange.source_row_id = verified_source(sender, source, values)
            resource = secondary_panel(sender, device.patient_code, values, sent_at, source)
        elif permits_legacy(sender) and valid_values(values):
            resource = standard_panel(sender, device.patient_code, values, sent_at)
        else:
            return "invalid", sender, wire_id
        if unsigned != unsigned_oru(sender, device.patient_code, values, sent_at, sequence, message_id, source=source):
            return "invalid", sender, wire_id
        outcome, _ = accept(message_id, sender, sent_at, sequence, resource, now)
        return outcome, sender, wire_id
    except (ValueError, KeyError, IndexError, OverflowError):
        return "invalid", sender, wire_id


def acknowledgement(wire_id: str, outcome: str, stamp: int, destination: str = "LAB-SENDER") -> bytes:
    header = message_header("MEDGUARD-RX", destination, stamp, "ACK^R01^ACK", control_id(str(uuid4())))
    return f"{header}\rMSA|{ACK_CODES[outcome]}|{wire_id}|{OUTCOMES[outcome]}\r".encode("ascii")


def address(endpoint) -> str:
    return f"{endpoint[0]}:{endpoint[1]}"


class Receiver(socketserver.TCPServer):
    allow_reuse_address = True

    def __init__(self, app: Flask, bind: str, port: int, fixture=None):
        self.app = app
        self.fixture = fixture
        self.next_pulse = 0
        super().__init__((bind, port), Handler)


    def serve_forever(self, poll_interval=0.5):
        self.service_actions()
        super().serve_forever(poll_interval)

    def service_actions(self):
        if self.fixture is not None:
            return
        stamp = int(time())
        if stamp >= self.next_pulse:
            self.next_pulse = stamp + 3
            with self.app.app_context():
                mark_service("mllp-receiver", stamp)
                db.session.commit()


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        with self.server.app.app_context():
            fixture = dict(self.server.fixture or {})
            exchange = Exchange("HL7", "ORU^R01 over MLLP", address(self.client_address),
                                address(self.request.getsockname()), perf_counter_ns(),
                                simulation_id=fixture.get("run_id"), fixture_attempt=fixture.get("attempt"), source_row_id=fixture.get("source_row_id"))
            try:
                payload = receive_frame(self.request)
            except (OSError, ValueError):
                payload = None
            now = int(time())
            begin_write()
            verification_time = fixture.get("verification_time", now)
            outcome, sender, wire_id = inspect_message(payload, exchange, verification_time) if payload else (
                "invalid", None, "UNKNOWN",
            )
            record(exchange, outcome, sender, now, f"ACK {ACK_CODES[outcome]} · {wire_id}")
            db.session.commit()
            try:
                self.request.settimeout(TIMEOUT)
                self.request.sendall(frame(acknowledgement(wire_id, outcome, now, sender or "LAB-SENDER")))
            except OSError:
                current_app.logger.info("telemetry protocol=HL7 ack=not_delivered")


def exchange_ack(payload: bytes, port: int, *, host: str = "127.0.0.1") -> bytes:
    with socket.create_connection((host, port), timeout=TIMEOUT) as connection:
        connection.sendall(frame(payload))
        return receive_frame(connection)


def send(payload: bytes, message_id: str, port: int) -> tuple[str, str]:
    return parse_ack(exchange_ack(payload, port), message_id)


def parse_ack(payload: bytes, message_id: str, *, allow_unknown=False) -> tuple[str, str]:
    response = payload.decode("ascii")
    segments = response.rstrip("\r").split("\r")
    fields = segments[1].split("|") if len(segments) == 2 else []
    if (not segments[0].startswith("MSH|") or "|ACK^R01^ACK|" not in segments[0]
            or len(fields) != 4 or fields[0] != "MSA" or fields[1] not in {"AA", "AE", "AR"}
            or (fields[2] != control_id(message_id) and not (allow_unknown and fields[2] == "UNKNOWN" and fields[1] == "AR"))):
        raise ValueError("Unexpected or uncorrelated HL7 acknowledgement")
    return fields[1], fields[3]


@click.command("mllp-receiver")
@click.option("--port", type=click.IntRange(1, 65535), default=2575, show_default=True)
@click.option("--container-network", is_flag=True, help="Listen on the dedicated Docker network.")
@with_appcontext
def receiver_command(port: int, container_network: bool) -> None:
    """Receive authenticated synthetic ORU messages over local MLLP."""
    bind = "0.0.0.0" if container_network else "127.0.0.1"
    with Receiver(current_app._get_current_object(), bind, port) as receiver:
        click.echo(f"MedGuard MLLP listening on {bind}:{port}")
        signal(SIGTERM, lambda *_: Thread(target=receiver.shutdown, daemon=True).start())
        receiver.serve_forever()


def main():
    parser = argparse.ArgumentParser(description="Send a synthetic HL7 v2.5.1 observation to localhost.")
    parser.add_argument("--monitor", default="SIM-MON-04")
    parser.add_argument("--patient", default="SIM-PT-04")
    parser.add_argument("--port", type=int, default=2575)
    parser.add_argument("--seed", type=int, default=404)
    parser.add_argument("--index", type=int, default=0)
    args = parser.parse_args()
    load_dotenv(dotenv_path=".env")
    master = os.environ.get("MEDGUARD_HMAC_KEY", "")
    if len(master) < 32 or not 1 <= args.port <= 65535:
        parser.error("Set the lab HMAC key and use a port between 1 and 65535.")
    message_id = str(uuid4())
    try:
        payload = encode_oru(master, args.monitor, args.patient, synthetic_values(args.seed, args.index),
                             int(time()), time_ns(), message_id)
        code, result = send(payload, message_id, args.port)
    except (ValueError, OSError):
        parser.exit(1, "The local MLLP exchange failed. Check the receiver and lab identifiers.\n")
    print(f"ACK {code} · {message_id} · {result}")
    if code != "AA":
        parser.exit(1)


if __name__ == "__main__":
    main()
