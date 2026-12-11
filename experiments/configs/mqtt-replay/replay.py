#!/usr/bin/env python3
"""Persistent QoS 1 MQTT publisher for per-second replay rates.

One connection spans the entire profile. Publishing is **open-loop**
(ADR-0022): every message goes out on its schedule, and a reader thread
matches PUBACKs as they arrive, so a slow acknowledgement delays nothing
behind it. A message not acknowledged by the end of the run plus a grace
period counts as failed. The process still fails outright on a lost
connection, or when the publisher itself falls behind its own schedule.
This avoids the startup gaps of spawning emqtt-bench for every distinct
second-rate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import select
import socket
import sys
import threading
import time
from pathlib import Path


def remaining_length(value: int) -> bytes:
    out = bytearray()
    while True:
        digit = value % 128
        value //= 128
        if value:
            digit |= 128
        out.append(digit)
        if not value:
            return bytes(out)


def utf8_field(value: str) -> bytes:
    encoded = value.encode("utf-8")
    return len(encoded).to_bytes(2, "big") + encoded


def read_exact(connection: socket.socket, count: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < count:
        part = connection.recv(count - len(chunks))
        if not part:
            raise ConnectionError("MQTT socket closed before acknowledgement")
        chunks.extend(part)
    return bytes(chunks)


def read_packet(connection: socket.socket) -> tuple[int, bytes]:
    header = read_exact(connection, 1)[0]
    length = 0
    factor = 1
    for _ in range(4):
        digit = read_exact(connection, 1)[0]
        length += (digit & 127) * factor
        if not digit & 128:
            break
        factor *= 128
    else:
        raise ValueError("invalid MQTT remaining length")
    return header, read_exact(connection, length)


def connect(connection: socket.socket, client_id: str) -> None:
    body = utf8_field("MQTT") + bytes((4, 2, 0, 120)) + utf8_field(client_id)
    connection.sendall(bytes((0x10,)) + remaining_length(len(body)) + body)
    header, payload = read_packet(connection)
    if header != 0x20 or len(payload) != 2 or payload[1] != 0:
        raise RuntimeError(f"MQTT CONNACK rejected: header={header:#x}, payload={payload.hex()}")


class PipelinedPublisher:
    """Open-loop QoS 1 publishing over one MQTT connection (ADR-0022).

    ``publish`` sends and returns without waiting; a daemon thread reads
    PUBACKs and records each one's latency. Until 26/09/2026 every publish
    waited for its own PUBACK, which made the generator closed-loop: the
    offered rate depended on the system under test, and one acknowledgement
    arriving ~250 ms late on the measurement machine pushed the schedule
    past its lag bound and aborted a whole 900 s run.

    Packet IDs cycle through 1..65535. Reusing one that is still awaiting its
    PUBACK would make the two messages indistinguishable, so that raises
    instead: 65535 messages in flight is a system-under-test failure, not a
    generator one.
    """

    def __init__(self, connection: socket.socket, *, clock=time.monotonic) -> None:
        self._connection = connection
        self._clock = clock
        self._lock = threading.Lock()
        self._in_flight: dict[int, float] = {}
        self._next_id = 1
        self._stopping = False
        self.error: BaseException | None = None
        self.sent = 0
        self.acked = 0
        self.max_in_flight = 0
        self.ack_latencies_s: list[float] = []
        self._reader = threading.Thread(target=self._read_acks, name="puback-reader", daemon=True)
        self._reader.start()

    def publish(self, topic: str, payload: bytes) -> None:
        if self.error is not None:
            raise RuntimeError(f"acknowledgement reader failed: {self.error}") from self.error
        with self._lock:
            packet_id = self._next_id
            if packet_id in self._in_flight:
                raise RuntimeError("65535 publishes awaiting PUBACK: the broker has stopped acknowledging")
            self._next_id = packet_id % 65535 + 1
            self._in_flight[packet_id] = self._clock()
            self.sent += 1
            self.max_in_flight = max(self.max_in_flight, len(self._in_flight))
        body = utf8_field(topic) + packet_id.to_bytes(2, "big") + payload
        self._connection.sendall(bytes((0x32,)) + remaining_length(len(body)) + body)

    def _read_acks(self) -> None:
        try:
            while True:
                # Wait for readability at a packet boundary only. A timeout
                # inside read_packet would discard a partially-read packet and
                # desynchronise the stream, so there it is a real error.
                readable, _, _ = select.select([self._connection], [], [], 0.5)
                if not readable:
                    if self._stopping:
                        return
                    continue
                header, reply = read_packet(self._connection)
                now = self._clock()
                if header == 0xD0:  # PINGRESP
                    continue
                if header != 0x40 or len(reply) != 2:
                    raise RuntimeError(f"unexpected MQTT packet: header={header:#x}, payload={reply.hex()}")
                packet_id = int.from_bytes(reply, "big")
                with self._lock:
                    sent_at = self._in_flight.pop(packet_id, None)
                    if sent_at is None:
                        raise RuntimeError(f"PUBACK for packet {packet_id}, which is not in flight")
                    self.acked += 1
                    self.ack_latencies_s.append(now - sent_at)
        except BaseException as exc:  # surfaced to the publishing thread
            if not self._stopping:
                self.error = exc

    def drain(self, grace_seconds: float) -> int:
        """Wait up to ``grace_seconds`` for outstanding PUBACKs; return how
        many never arrived. Each of those counts as a failed publish."""
        deadline = self._clock() + grace_seconds
        while self._clock() < deadline and self.error is None:
            with self._lock:
                if not self._in_flight:
                    break
            time.sleep(0.01)
        self._stopping = True
        with self._lock:
            return len(self._in_flight)

    def latency_summary(self) -> str:
        values = sorted(self.ack_latencies_s)
        if not values:
            return "puback_latency_ms: none"

        def pick(q: float) -> float:
            return values[min(len(values) - 1, int(q * len(values)))] * 1000

        return (
            f"puback_latency_ms: p50={pick(0.5):.1f} p99={pick(0.99):.1f} max={values[-1] * 1000:.1f} "
            f"max_in_flight={self.max_in_flight}"
        )


def load_rates(rate_file: Path, *, allow_provisional: bool) -> list[int]:
    provenance_path = rate_file.with_suffix(".provenance.json")
    provenance = json.loads(provenance_path.read_text())
    rate_bytes = rate_file.read_bytes()
    if hashlib.sha256(rate_bytes).hexdigest() != provenance["rate_sha256"]:
        raise ValueError("rate-file SHA-256 differs from its provenance sidecar")
    if not provenance.get("campaign_ready") and not allow_provisional:
        raise ValueError("trace is provisional; local pilots require --allow-provisional")
    rates = json.loads(rate_bytes)
    if not isinstance(rates, list) or not rates or any(type(rate) is not int or rate <= 0 for rate in rates):
        raise ValueError("rate file must contain positive integer rates for each second")
    if len(rates) != provenance["replay_seconds"]:
        raise ValueError("rate count differs from provenance sidecar")
    return rates


def payload_bytes(config: dict) -> bytes:
    body = dict(config.get("payload", {"status": "free"}))
    target = int(config["payload_bytes"])
    raw = json.dumps(body, separators=(",", ":")).encode()
    if len(raw) > target:
        raise ValueError(f"payload is {len(raw)} bytes, exceeding configured {target}")
    if len(raw) == target:
        return raw
    body["padding"] = ""
    overhead = len(json.dumps(body, separators=(",", ":")).encode())
    if overhead > target:
        raise ValueError(f"cannot pad JSON payload to configured {target} bytes")
    body["padding"] = "x" * (target - overhead)
    raw = json.dumps(body, separators=(",", ":")).encode()
    if len(raw) != target:
        raise AssertionError("payload padding did not reach configured byte size")
    return raw


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--rate-file", type=Path)
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--seconds-limit", type=int, help="short local pilot only")
    parser.add_argument("--allow-provisional", action="store_true", help="local pilot only; never a campaign")
    parser.add_argument("--max-lag-ms", type=float, default=100.0)
    parser.add_argument("--ack-grace-seconds", type=float, default=10.0,
                        help="how long to wait for outstanding PUBACKs after the last publish")
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    if int(config.get("qos", -1)) != 1:
        raise ValueError("persistent replay requires qos=1 for PUBACK accounting")
    profile = config["profile"]
    rate_file = args.rate_file or Path(profile["rate_file"])
    rates = load_rates(rate_file, allow_provisional=args.allow_provisional)
    if len(rates) != int(profile["duration_seconds"]):
        raise ValueError("rate-file length differs from configured replay duration")
    if args.seconds_limit is not None:
        if not args.allow_provisional or args.seconds_limit <= 0:
            parser.error("--seconds-limit requires --allow-provisional and a positive value")
        rates = rates[:args.seconds_limit]
    topic = config["topic_template"].replace("{neighbourhood}", "1").replace(
        "{twin_interface}", "ngsi-ld-city-parkingspot"
    ).replace("{instance}", "ngsi-ld-city-parkingspot-001")
    if "%i" in topic:
        topic = topic.replace("%i", "001")
    payload = payload_bytes(config)
    host = args.host or config["broker_host"]
    port = args.port or int(config["broker_port"])
    published = 0
    max_lag = 0.0
    publisher: PipelinedPublisher | None = None
    try:
        with socket.create_connection((host, port), timeout=5) as connection:
            connection.settimeout(5)
            connect(connection, f"ktwin-replay-{int(time.time())}")
            publisher = PipelinedPublisher(connection)
            start = time.monotonic()
            for second, rate in enumerate(rates):
                for index in range(rate):
                    target = start + second + (index + 0.5) / rate
                    time.sleep(max(0, target - time.monotonic()))
                    lag = time.monotonic() - target
                    max_lag = max(max_lag, lag)
                    if lag * 1000 > args.max_lag_ms:
                        raise RuntimeError(f"schedule lag {lag * 1000:.1f} ms exceeds {args.max_lag_ms} ms")
                    publisher.publish(topic, payload)
                    published += 1
            time.sleep(max(0, start + len(rates) - time.monotonic()))
            unacked = publisher.drain(args.ack_grace_seconds)
            if publisher.error is not None:
                raise RuntimeError(f"acknowledgement reader failed: {publisher.error}")
            connection.sendall(b"\xe0\x00")
    except Exception as exc:
        print(f"replay error: {exc}", file=sys.stderr)
        acked = publisher.acked if publisher is not None else 0
        print(f"pub_succ(total): {acked}")
        print(f"pub_fail(total): {max(1, published - acked)}")
        return 1
    print(f"pub_succ(total): {publisher.acked}")
    print(f"pub_fail(total): {unacked}")
    print(f"max_schedule_lag_ms: {max_lag * 1000:.3f}")
    print(publisher.latency_summary())
    print(f"payload_bytes: {len(payload)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
