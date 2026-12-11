# Huawei per-second trace preparation

The [SIR Lab 2023 release](https://github.com/sir-lab/data-release/blob/main/README_data_release_2023.md)
contains private-cloud request counts at native one-second resolution.
Download its `Requests per second` archive to `.local/requests_second.zip`.
For a local shape pilot, run:

```sh
python3 experiments/traces/prepare_huawei.py \
  --archive .local/requests_second.zip --day 0 --function 28 \
  --peak-hz 40 --out .local/traces/huawei-day000-f28-40hz.json
```

The script requires all 86,400 consecutive source seconds, sums each source
minute into one replay second, and writes 1,440 integer rates plus a sidecar
with the archive SHA-256, exact member, function, scaling factor and checks.
Function 28 was chosen for a pilot because day 0 is continuously active and
has substantial within-day variation; it is not a pre-registered campaign
sample. The 40 Hz cap is provisional. No interpolation or claim of measured
capacity is involved.

The matrix still points at a synthetic placeholder and marks the diurnal
scenario contingent. Do not use this pilot file as a campaign trace until
the capacity scale and sample selection are pre-registered and validated.
The old `emqtt-bench` wrapper starts a new process for each distinct rate;
the day-0/function-28 pilot has 538 rate changes in 1,440 seconds. The
`configs/mqtt-replay/replay.py` publisher holds one MQTT connection and waits
for every QoS 1 acknowledgement. It requires a provenance sidecar and refuses
provisional input unless the local pilot explicitly passes
`--allow-provisional`.

The short Mac broker smoke on 23/09/2026 used the first six replay seconds:

```sh
python3 experiments/configs/mqtt-replay/replay.py \
  experiments/configs/emqtt-bench/diurnal.json \
  --rate-file .local/traces/huawei-day000-f28-40hz.json \
  --host 127.0.0.1 --port 19883 --seconds-limit 6 --allow-provisional
```

With a port-forward to the local RabbitMQ service, it received 120/120 QoS 1
PUBACKs, reported zero publish failures, 256-byte JSON payloads and a maximum
schedule lag of 5.089 ms.
This tests broker delivery and pacing for a short segment only; it does not
establish 24-minute endurance, collector acceptance, or a campaign scale.
