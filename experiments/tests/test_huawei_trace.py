from __future__ import annotations

import importlib.util
import json
from pathlib import Path


def test_minute_compression_sums_without_interpolating() -> None:
    path = Path(__file__).resolve().parents[1] / "traces/prepare_huawei.py"
    spec = importlib.util.spec_from_file_location("prepare_huawei", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.compress_counts([1] * 60 + [0] * 30 + [2] * 30) == [60, 60]


def test_replay_payload_preserves_status_at_configured_byte_size() -> None:
    path = Path(__file__).resolve().parents[1] / "configs/mqtt-replay/replay.py"
    spec = importlib.util.spec_from_file_location("mqtt_replay", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    payload = module.payload_bytes({"payload": {"status": "free"}, "payload_bytes": 256})
    assert len(payload) == 256
    assert json.loads(payload)["status"] == "free"
