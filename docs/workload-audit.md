# Smart City workload provenance and campaign gates

Audited 23/09/2026 against the local, pinned upstream clones. This page distinguishes
what KTWIN actually ships from settings introduced for this thesis. It is a
pre-campaign audit, not a result.

## Upstream sample inventory

`ktwin-smart-cities-dtd` at commit
`dd4d55b9702f6ada55f0e1f91f03a085526a818c` contains these six Twin
Interfaces and Twin Instance documents in the minimal Smart City slice. The
counts below come from parsing every YAML document under `dtdl/` and grouping
`kind: TwinInstance` by `spec.interface`.

| Twin Interface | Sample instances | Source |
|---|---:|---|
| `ngsi-ld-city-parkingspot` | 1 | `dtdl/Parking/ParkingSpot/` |
| `city-pole` | 10 | `dtdl/City Object/` |
| `ngsi-ld-city-streetlight` | 10 | `dtdl/Streetlights/` |
| `ngsi-ld-city-offstreetparking` | 1 | `dtdl/Parking/Off Street Parking/` |
| `ngsi-ld-city-device` | 1 | `dtdl/crossdomain/` |
| `s4city-city-neighborhood` | 1 | `dtdl/Administrative Area/` |

The old scenario files instead contained five generic sensor names and 108
instances per neighbourhood. Those names and counts have been replaced in
`experiments/scenarios/smart-city-{1n,5n}.json` with the sample inventory
above. This is a provenance correction, not evidence that the instances are
all running.

The upstream Twin Instance YAML for the device, off-street parking, parking
spot and streetlight types lacks CRD-required relationship targets. Before
this repair, the local cluster admitted only the neighbourhood and ten poles.
The larger upstream `usecases/neighborhood` slice contains 2,631 instances,
but its graph text has 2,126 unresolved links; it is not a clean substitute.

`experiments/scenarios/smart_city_inventory.py` now builds an explicitly
**thesis-authored slice**: it retains six source types and 24 identities per
neighbourhood, repairs relationships to targets within the slice, and gives
each added neighbourhood distinct names. This changes the source graph and
must not be described as an unmodified KTWIN dataset. On 23/09/2026,
server-side dry runs admitted all 24 one-neighbourhood and 120
five-neighbourhood objects. The 24 one-neighbourhood objects were applied to
the dedicated `k3d-ktwin-thesis` cluster and verified with zero unresolved
relationships. Five-neighbourhood live deployment and capacity validation
remain contingent.
The pinned `city-pole` Twin Interface also spells its `refNeighborhood`
target `s4city-city-neighbourhood`, while its own instances and the admitted
target interface use `s4city-city-neighborhood`. Every arm now applies that
one interface-declaration correction. A live check found that every
relationship in the repaired 24-instance graph has a declared name and
matching target type, beyond the API server's schema admission.

## Cadence and ODTE targets

`ktwin-smart-cities-devices` at commit
`fc29a27c20ec03f4f9f647638e356976646bee08` uses variable publisher
windows. Those are not fixed per-interface source cadence. The controlled
schedule for this thesis is in
`experiments/scenarios/smart-city-cadence.json`: parking spot every 30 s,
streetlight every 60 s, device every 60 s. Pole, off-street parking and
neighbourhood are aggregation/command interfaces, not direct physical
PT→DT publishers, so they have no invented nominal period or ODTE target.
The load generator gives each measured identity its nominal updates and
places the remaining stress traffic on the parking spot. Consequently the
parking spot's actual update rate exceeds its nominal rate under load; its
reliability term caps at one.
The core ramp, burst and dropout profiles are synthetic controlled shapes;
the 24h→24min compression belongs only to the contingent diurnal replay.

The declared `T_d` rule is the largest collector histogram bucket no greater
than one tenth of the nominal period: 2 s for parking spot, 5 s for
streetlight and device. The collector, recording rules, EAC, generated
overlays and workload descriptions now use those same three targets.
This is a **thesis-controlled timing construct**, not a measured property
of the upstream publishers.

A 65-second local functional pilot on 23/09/2026 sent 407 QoS 1 MQTT
messages (`pub_fail=0`, maximum schedule lag 5.034 ms). After a fresh
collector restart, its counters recorded 407 received and 407 accepted:
394 parking spot, 11 streetlight (all ten identities observed), and two
device observations. The publisher uses the upstream live topic convention
`ktwin.real.<interface>.<instance>`. Evidence is under
`.local/pilots/workload-inventory-20260923/`; it is not campaign data.

The full 900-second Mac functional rehearsal is recorded under
`.local/pilots/smart-city-full-20260923T1128Z/summary.json` and remains
outside `experiments/runs/`. The steady ramp published 20,250 messages
(`pub_fail=0`, maximum schedule lag 67.643 ms); the collector received and
accepted all 20,250 with no malformed, unknown-interface or instance-cap
rejections. The full device-dropout profile published 20,240 messages
(`pub_fail=0`, maximum lag 43.778 ms), all accepted. Its two selected
streetlights each had ten observations, against fifteen for every unaffected
streetlight and the device. Onset and recovery markers were 300.003 s apart.
For the affected pair, ODTE was 1.0 before dropout, became undefined with
reliability 0 when the 300-second window contained no observations, and
returned to 1.0 by second 885; a control streetlight stayed at 1.0. Two
earlier dropout attempts aborted on transient publisher schedule lag at
121.1 ms and 571.6 ms and are preserved separately as failed pilots. The
successful run used a 5-second abort guard but measured a real maximum lag
below the original 100 ms guard; none of these runs is comparative data.
The lag aborts were the publisher waiting on each PUBACK (closed-loop); it is
open-loop since 26/09/2026, with the 100 ms guard restored
([ADR-0022](decisions/ADR-0022-open-loop-mqtt-publisher.md)).

The full ramp also exposed an independent service-delivery fault: the
parking dispatcher resolved its plain microservice Service subscriber to
port 80, while the operator rendered only port 8080. Its queue accumulated
about 22,000 ready messages and 100 unacknowledged, despite complete
collector acceptance. The operator now renders a port-80 alias to the
application port (`src/operator_patch/README.md`); the rebuilt operator
reconciled the live Service, and a clean 65-second, 407-message smoke left
the parking queue at zero. It was also zero after the full successful
dropout. Other downstream queues remain a separate campaign gate: after the
full dropout, off-street parking held 19,983 ready and 100 unacknowledged
commands, and streetlight held 49 ready and 100 unacknowledged events. These
pilot queues were purged after their counts were saved; all three interface
queues are now empty with their dispatchers restored. The
publisher/collector result therefore does not establish complete
Twin-Service delivery or steady-state capacity.

On 24/09/2026 the missing downstream dependency was identified. The event
store still targeted `scylla-client.ktwin.svc.cluster.local`, but the
ScyllaCluster had been deleted after its earlier smoke test. The event-store
`/latest` endpoint returned HTTP 500, and the streetlight service logs showed
CloudEvent parse errors when they tried to decode that error response. A
single-node ScyllaCluster and the upstream event-store's three-table schema
were added under `src/manifests/platform/ktwin-bringup/`. A fresh 65-second,
407-message MQTT pilot had zero publication failures, all ten streetlights
and the off-street parking twin returned HTTP 200 from `/latest`, and the
parking, streetlight and off-street queues each drained to zero ready and
unacknowledged. Evidence is in `.local/pilots/service-delivery-20260924/`.
This closes the functional delivery fault; sustained 900-second service
capacity and cross-arm delivery remained to be verified at that point.

The 24/09/2026 seven-arm repeat sent real k6 and MQTT probes in every active
arm. All seven arms passed observed-mode/policy/replica-bound and probe
checks (`.local/pilots/cross-arm-20260924-111201/`). Reapplying the
predictive overlay restored its declared modes and controller ConfigMaps.
Three `spec.executionMode` fields differed from the initial snapshot because
the predictive controller had already changed them before the pilot; the
rehearsal now records that dynamic difference separately.

A full 900-second mixed burst published all 8,700 MQTT messages with zero
failures and at most 31.329 ms schedule lag. The new
`experiments/rehearsal/service_delivery.py` acceptance gate found fresh
event-store entries for all ten streetlights, the device and off-street
parking, and the parking/streetlight/off-street queues drained. Its first
HTTP path used a Mac `kubectl port-forward`; k6 generated 8,699 events but 66
requests failed with connection timeouts/EOF, so that HTTP run is invalid.
A 120-second in-cluster k6 burst diagnostic then generated 1,999 events with
zero failed requests or dropped iterations. The first full in-cluster repeat
was interrupted after 378 MQTT publications: RabbitMQ's 512 MiB laptop
limit set a publisher-blocking memory alarm at 09:08:30 UTC, followed by the
publisher's socket timeout. Its k6 Job expired before logs were captured,
so that attempt has no valid HTTP result. The local RabbitMQ manifest now
requests and limits 1 GiB, and the k6 Job retains its logs for 24 hours.
Evidence for this failed repeat is in
`.local/pilots/burst-20260924/mqtt-mixed-repeat.log` and the RabbitMQ pod
log. The 1 GiB repeat completed both generator paths: MQTT published 8,700
messages without failure; in-cluster k6 sent 8,699 HTTP requests with zero
HTTP failures or dropped iterations, within the 1% count gate. RabbitMQ
reported no memory alarm. The downstream gate then found that the RabbitMQ
restart had left `mqtt-dispatcher-queue` with **8,700 ready messages and zero
consumers**. Service queues alone were empty and gave a false impression of
delivery. Restarting `mqtt-dispatcher` consumed the ingress backlog; fresh
event-store records appeared for all twelve identities, and all queues
drained. This recovered run is not a valid sustained end-to-end pass because
delivery occurred after the load window.

`experiments/rehearsal/service_delivery.py` now includes the MQTT ingress
queue and offers `--preflight` to require all four queues empty with active
consumers before load. The clean 900-second repeat passed that preflight and
completed with 8,700 MQTT publications (zero failures, 10.249 ms maximum
publisher schedule lag), 8,699 HTTP requests (zero failures, no dropped
iterations), fresh event-store records for all twelve identities, and all
four queues drained with active consumers. RabbitMQ logged no memory alarm.
Its raw results are under `.local/pilots/burst-20260924/mixed-clean-preflight/`.
The Mac functional pass establishes the integrated path; it is not
comparative thesis data.
The real campaign driver also checks `mqtt-dispatcher-queue` for a live
consumer and no old backlog before every Smart City run, after applying its
system arm. A generator PUBACK alone does not establish downstream delivery.

## Additional campaign gates exposed by this audit

- The default matrix is formally narrowed to one neighbourhood: steady ramp,
  burst and device dropout, seven active systems (21 cells). All
  five-neighbourhood scenarios remain contingent. Version 2 of the analysis
  plan records this pre-data scope amendment without changing numeric margins.
- The campaign driver now applies each system overlay before every real
  run and checks the dedicated kubeconfig/context before touching a cluster.
  The Mac cross-arm pilot in `experiments/rehearsal/cross_arm.py` exercises
  switching separately from campaign records.
- The first cross-arm pilot found that fixed-replica baselines left
  `service.autoScaling.minScale/maxScale` on every Twin Interface. Generated
  nonfixed overlays now clear `minScale` and restore the upstream
  `maxScale: 20`; regression tests cover this transition. The repeat pilot
  passed all seven arms and restored exact Twin Interface specs and
  controller ConfigMaps (`.local/pilots/cross-arm-20260923-110840/`).
- Keep Mac pilots outside `experiments/runs/` so a later `make analyse`
  cannot mistake them for thesis campaign records.

The upstream article's `5 Neighborhood - Total Event Count per second.csv`
has 30-second sample spacing (57 data rows), so it cannot supply a real
per-second replay shape by interpolation. The Huawei 2023 private-cloud
request trace is genuinely per second. Its 1.27 GB source archive is now
downloaded and hashed (SHA-256
`b8978fd18e2060f3182c5e7fd6789316eaf9a773dd246bd6e3c26334034220ca`).
`experiments/traces/prepare_huawei.py` derives a 1,440-second shape from
day 0, function 28, with provenance. The 40 Hz pilot cap is deliberately
marked uncalibrated; `diurnal-rate-placeholder.json` remains the matrix's
input and the scenario is contingent. That pilot shape changes rate 538
times, so the old per-segment `emqtt-bench` launcher cannot replay it
faithfully. A persistent QoS 1 publisher under
`experiments/configs/mqtt-replay/` passed a six-second real-broker smoke
(120/120 PUBACKs, zero failures, 256-byte payloads, 5.089 ms maximum schedule
lag). Full
duration and capacity calibration remain pending.

`smart-city-1n` now carries `campaign_ready: true` for the workload gate;
before any real run the harness compares the target cluster's complete
Twin Instance graph against the declared 24-object inventory. The 5n
workload remains `campaign_ready: false`. Campaign measurements still require
the separate Linux host preflight and full-run fidelity checks.
