"""The open-loop MQTT publisher (ADR-0022), against a fake broker whose
PUBACKs can be delayed, withheld or forged per message."""

from __future__ import annotations

import importlib.util
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

import pytest

ROOT = Path(__file__).resolve().parents[2]
REPLAY_DIR = ROOT / "experiments/configs/mqtt-replay"


def _replay():
    sys.path.insert(0, str(REPLAY_DIR))
    spec = importlib.util.spec_from_file_location("replay_under_test", REPLAY_DIR / "replay.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


replay = _replay()


class FakeBroker:
    """Accepts one MQTT connection. ``ack_delay(n)`` gives the delay in
    seconds before PUBACKing the n-th PUBLISH (0-based), or ``None`` to never
    acknowledge it. ``forged_ack`` sends one PUBACK for a packet ID that was
    never published, straight after the first PUBLISH."""

    def __init__(self, ack_delay: Callable[[int], float | None] = lambda n: 0.0, forged_ack: int | None = None):
        self._server = socket.socket()
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(1)
        self.port = self._server.getsockname()[1]
        self._ack_delay = ack_delay
        self._forged_ack = forged_ack
        self.published = 0
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        conn, _ = self._server.accept()
        send_lock = threading.Lock()

        def ack_later(packet_id: bytes, delay: float) -> None:
            time.sleep(delay)
            with send_lock:
                try:
                    conn.sendall(b"\x40\x02" + packet_id)
                except OSError:
                    pass

        try:
            header, _ = replay.read_packet(conn)
            assert header == 0x10
            conn.sendall(b"\x20\x02\x00\x00")
            while True:
                header, body = replay.read_packet(conn)
                if header == 0xE0:
                    return
                topic_len = int.from_bytes(body[:2], "big")
                packet_id = body[2 + topic_len:4 + topic_len]
                n = self.published
                self.published += 1
                if n == 0 and self._forged_ack is not None:
                    with send_lock:
                        conn.sendall(b"\x40\x02" + self._forged_ack.to_bytes(2, "big"))
                delay = self._ack_delay(n)
                if delay is not None:
                    threading.Thread(target=ack_later, args=(packet_id, delay), daemon=True).start()
        except (OSError, ConnectionError):
            return
        finally:
            conn.close()
            self._server.close()


def _connected(broker: FakeBroker) -> socket.socket:
    connection = socket.create_connection(("127.0.0.1", broker.port), timeout=5)
    connection.settimeout(5)
    replay.connect(connection, "test-client")
    return connection


def test_a_slow_acknowledgement_does_not_delay_the_messages_behind_it() -> None:
    # Regression (26/09/2026): the synchronous publisher waited for each
    # PUBACK, so one acknowledgement ~250 ms late on the measurement machine
    # pushed the schedule past its 100 ms bound and aborted a 900 s run.
    broker = FakeBroker(ack_delay=lambda n: 0.4 if n == 3 else 0.0)
    connection = _connected(broker)
    publisher = replay.PipelinedPublisher(connection)
    slowest_call = 0.0
    for _ in range(20):
        before = time.monotonic()
        publisher.publish("ktwin.real.x.y", b"{}")
        slowest_call = max(slowest_call, time.monotonic() - before)
        time.sleep(0.01)
    assert slowest_call < 0.05, "publish() must not wait for an acknowledgement"
    assert publisher.drain(2.0) == 0
    assert publisher.error is None
    assert publisher.acked == publisher.sent == 20
    assert max(publisher.ack_latencies_s) >= 0.4
    assert publisher.max_in_flight >= 2
    connection.close()


def test_unacknowledged_publishes_count_as_failed_after_the_grace_period() -> None:
    broker = FakeBroker(ack_delay=lambda n: None if n in (5, 6) else 0.0)
    connection = _connected(broker)
    publisher = replay.PipelinedPublisher(connection)
    for _ in range(10):
        publisher.publish("t", b"{}")
    assert publisher.drain(0.5) == 2
    assert publisher.acked == 8
    connection.close()


def test_a_puback_for_a_packet_never_sent_is_an_error() -> None:
    broker = FakeBroker(forged_ack=999)
    connection = _connected(broker)
    publisher = replay.PipelinedPublisher(connection)
    publisher.publish("t", b"{}")
    deadline = time.monotonic() + 2
    while publisher.error is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert "not in flight" in str(publisher.error)
    with pytest.raises(RuntimeError, match="acknowledgement reader failed"):
        publisher.publish("t", b"{}")
    connection.close()


def test_latency_summary_names_its_percentiles() -> None:
    broker = FakeBroker()
    connection = _connected(broker)
    publisher = replay.PipelinedPublisher(connection)
    for _ in range(5):
        publisher.publish("t", b"{}")
    publisher.drain(2.0)
    assert publisher.latency_summary().startswith("puback_latency_ms: p50=")
    connection.close()


def test_smart_city_publisher_survives_a_slow_ack_end_to_end() -> None:
    """The real publisher script, three seconds of the dropout scenario's
    schedule, one acknowledgement held for 400 ms: under the synchronous
    publisher this exited 1 with 'schedule lag ... exceeds 100.0 ms'."""
    broker = FakeBroker(ack_delay=lambda n: 0.4 if n == 2 else 0.0)
    result = subprocess.run(
        [sys.executable, str(REPLAY_DIR / "smart_city.py"), "smart-city-1n-device-dropout",
         "--seconds-limit", "3", "--host", "127.0.0.1", "--port", str(broker.port), "--ack-grace-seconds", "2"],
        capture_output=True, text=True, timeout=30, cwd=ROOT,
    )
    assert result.returncode == 0, result.stderr
    assert "pub_fail(total): 0" in result.stdout
    succ = int(result.stdout.split("pub_succ(total): ")[1].split()[0])
    assert succ == broker.published > 0
    assert "puback_latency_ms: p50=" in result.stdout


def test_smart_city_publisher_reports_what_it_published_per_interface_and_carries_work() -> None:
    """Campaign 2: one PUBLISHED line per interface (the completion ratio's
    denominator) and the scenario's work_ms on parking spot events only."""
    broker = FakeBroker()
    result = subprocess.run(
        [sys.executable, str(REPLAY_DIR / "smart_city.py"), "smart-city-1n-dropout-control",
         "--cadence", "experiments/scenarios/smart-city-cadence-c2.json",
         "--seconds-limit", "3", "--host", "127.0.0.1", "--port", str(broker.port), "--ack-grace-seconds", "2"],
        capture_output=True, text=True, timeout=30, cwd=ROOT,
    )
    assert result.returncode == 0, result.stderr
    published = {
        line.split()[1]: int(line.split()[2])
        for line in result.stdout.splitlines() if line.startswith("PUBLISHED ")
    }
    assert sum(published.values()) == broker.published
    assert published.get("ngsi-ld-city-parkingspot", 0) > 0
