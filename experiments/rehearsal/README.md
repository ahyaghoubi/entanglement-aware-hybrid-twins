# Local real-generator dropout rehearsal

This is a **functional rehearsal**, not a campaign or a source of thesis
performance results (ADR-0015). It uses one local Smart City deployment,
two parking device identities, real MQTT traffic and the existing collector,
EAC, operator and RabbitMQ paths. It does not validate the full five-neighbourhood
inventory or manufacturing actuation.

## Run

Start Docker Desktop and the existing `ktwin-thesis` k3d containers. Use the
repository's dedicated `.local/kubeconfig-ktwin-thesis.yaml`; the script always
passes this file and `--context k3d-ktwin-thesis`, including during restoration.
It never changes the shell's default context.

The images are native arm64 on this machine, pinned by digest in `dropout.py`:

- emqx/emqtt-bench 0.6.1
- grafana/k6 1.2.3

```sh
python3 experiments/rehearsal/dropout.py
python3 experiments/rehearsal/summarise.py experiments/runs/rehearsal-YYYYMMDD-HHMMSS
```

The driver creates a private output directory, backs up the live configuration,
checks the real k6 ramp against the broker, then runs two concurrent MQTT
publishers through `configs/emqtt-bench/invoke.sh`. One publisher stops and
resumes; the other continues. Publisher-side injection markers define the
observed onset and recovery, rather than a timer in the summary script.

Temporary settings are deliberately small: 60-second collector window,
one update per second per parking instance, 15-second sustained breach and
5-second EAC polling. The EAC is paused through warm-up and its forecast rule
is disabled for this rule-controller rehearsal. These settings are saved in
`environment.json`; they are **not** proposed campaign defaults.

`finally` restores the saved collector and EAC configuration, parking-interface
specification and EAC replica count. `restoration.json` checks equality. A forced
process kill or host shutdown can prevent `finally`; `restore.json` preserves
the values needed for manual restoration. The script assumes exclusive use of
these thesis components while running.

## Evidence and acceptance

Raw output lives only under gitignored `experiments/runs/`:

- `environment.json`, `restore.json`, `restoration.json`: setup and restoration.
- `k6-summary.json`, `k6.log`: real HTTP requests and the summary hook.
- `retained.log`, `dropout.log`: real generator output and injection markers.
- `observations.jsonl`: collector snapshots, EAC action counters and interface state.
- `summary.json`: functional checks, controller response, EAC counters and restoration status.

A successful broker publish alone is insufficient. Both identities must be
observed, ODTE must fall on the stopped identity and recover after resumption,
and the retained identity must stay healthy. The summary records both the EAC
action and the operator-observed mode. If no mode change occurs, it records that
as unobserved rather than substituting the observation-window duration.

## Integration findings (22/09/2026)

The configured MQTT topic must follow `ktwin/real/<interface>/<instance>`;
RabbitMQ maps the separators into the dot routing key used by KTWIN. The old
`ktwin/<neighbourhood>/<interface>/<instance>/state` template was incompatible.
A valid parking payload contains `status`; random `--size` bytes are not JSON.
Exact instance identities and graph relationships still need to match the
actual deployed scenario inventory.

The pinned emqtt-bench launcher ends in **unquoted `$@`**. A message argument
containing JSON formatting spaces is split, yet the publisher still reports
success. Compact JSON fixes the supplied parking payload; custom payloads with
spaces inside string values require a launcher that preserves arguments or a
payload template file. Verify collector acceptance, not merely PUBACKs.

v0.6.1 emits cumulative `pub_succ total=N` samples, omits zero failure counters,
and prints `publish complete`. The wrapper reads the last cumulative sample.
It infers zero failures only with explicit completion and acknowledgement of
every requested message, preserves a nonzero process exit, and leaves
incomplete counters unavailable.

k6's HTTP request now sends a structured CloudEvent with a fresh timestamp and
unique id. `TWIN_INTERFACE`, `TWIN_INSTANCE` and `TWIN_PAYLOAD` can override the
parking defaults. The ramp profile and summary parser have been exercised with
real k6. The full 900-second mixed burst passed a clean local functional
rehearsal on 24/09/2026. The wrk2 wrapper also passed a separate 60-second
real CloudEvent probe; the diurnal profile remains contingent and has only
had a short live publisher smoke.

## Additional Mac pilots (23/09/2026)

`python3 experiments/rehearsal/cross_arm.py` applies the seven local arms in
sequence, checks observed modes, policies and replica bounds, sends short
real k6/MQTT probes, and restores the declared `ours-predictive` state in a
`finally` block. Its evidence is under `.local/pilots/`, outside campaign
analysis input. The first run exposed fixed replica bounds leaking into later
arms; generated overlays now reset them explicitly. The repeat pilot checks
the declared final modes and controller ConfigMaps. Exact equality with the
initial Twin Interface snapshot is informational: the predictive controller
can legitimately change `spec.executionMode` while the pilot runs.

After a known MQTT batch, `python3 experiments/rehearsal/service_delivery.py
--since <unix-start-time> --out .local/pilots/service-delivery.json` verifies
fresh event-store records for all ten streetlights, the device and off-street
parking twin, then waits for the parking, streetlight and off-street queues to
drain. Forward `svc/event-store` to `127.0.0.1:18080` first. This is a
functional acceptance gate and stays outside `experiments/runs/`.

For the full 900-second mixed burst on the Mac, first forward RabbitMQ
`18883:1883` and event-store `18080:8080` in separate terminals. Then from
the repository root, with the dedicated kubeconfig/context selected:

```bash
export KUBECONFIG="$PWD/.local/kubeconfig-ktwin-thesis.yaml"
test "$(kubectl config current-context)" = k3d-ktwin-thesis
kubectl -n ktwin create configmap k6-burst-scripts \
  --from-file=experiments/configs/k6/burst.js \
  --from-file=experiments/configs/k6/common.js \
  --dry-run=client -o yaml | kubectl -n ktwin apply -f -
python3 experiments/rehearsal/service_delivery.py --preflight
kubectl -n ktwin delete job k6-full-burst-rehearsal --ignore-not-found
kubectl -n ktwin apply -f experiments/rehearsal/k6-full-burst-job.yaml
burst_start=$(date +%s)
python3 experiments/configs/mqtt-replay/smart_city.py smart-city-1n-burst --seed 42
kubectl -n ktwin wait --for=condition=complete job/k6-full-burst-rehearsal --timeout=1080s
kubectl -n ktwin logs job/k6-full-burst-rehearsal > .local/pilots/k6-full-burst.log
python3 experiments/rehearsal/service_delivery.py --since "$burst_start" \
  --out .local/pilots/full-burst-delivery.json
```

The k6 Job reaches the Broker through cluster networking because the Mac
port-forward returned intermittent timeouts during a first full burst. The
publisher and k6 summaries must each be checked for their own 8,700 target,
zero publish failures, zero dropped iterations and zero HTTP failures. The
first mixed in-cluster attempt encountered a RabbitMQ memory alarm with its
512 MiB local limit; the manifest now uses 1 GiB and retains the Job for a
day so its logs can be captured after interruption. After changing the broker
resource limit, restart `mqtt-dispatcher` if the ingress queue has zero
consumers; `--preflight` refuses to start the run until that queue and all
three service queues are empty with active consumers. This is a functional
pilot: the generator shares the local k3d VM with the SUT.

`python3 experiments/rehearsal/manufacturing_dtpt.py` exercises the optional
DT-to-PT collector API over real loopback HTTP with synthetic action requests,
three correlated completions and one heartbeat. It confirms T=1, R=0.75,
A=0.5 and ODTE=0.375. This is a component integration check, not a deployed
manufacturing twin or physical actuation.

`python3 experiments/rehearsal/netem_smoke.py` runs the existing netem
apply/teardown commands inside two temporary Docker containers. One-way
40 ms egress shaping raised mean ping RTT from 0.162 to 40.364 ms; teardown
returned it to 0.061 ms. This is an isolated command-path check. The
planned cloud/edge nodes, bidirectional link and 1% loss calibration remain
unbuilt; the profile's current 20 ping samples cannot resolve 1% loss to a
15% relative tolerance.
