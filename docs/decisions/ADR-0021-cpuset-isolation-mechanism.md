# ADR-0021: How the load generator and the cluster are pinned to disjoint cores

Date: 26/09/2026 · Status: accepted (provisional), before comparative measurements

## Context

[evaluation.md](../evaluation.md#method--rigour) requires the load generator to
be "pinned to dedicated physical cores via host-level cpusets, disjoint from
the k3d node containers", and states that Docker CPU limits are not an
isolation mechanism. `experiments/configs/cpuset/setup.sh` was written to do
this before any Linux machine existed, and had never been run.

Reading it before running it on the measurement machine (26/09/2026) showed
it did not isolate anything. It created two bare cgroups,
`/sys/fs/cgroup/generator.cpuset` and `/sys/fs/cgroup/k3d.cpuset`, wrote a CPU
list into each, and nothing (the script, the harness, or any documented
step) ever moved a process into either. The k3d node containers stayed in
Docker's own `system.slice/docker-<id>.scope` cgroups, unpinned. Had it been
applied:

- preflight's `cpuset_generator_disjoint_from_cluster` would have passed,
  because it only compared the two CPU lists;
- `generator_cpu_fraction` and `sut_cpu_fraction` would have been read from
  two empty cgroups, recorded as a measured `0.0`, and passed
  `check_generator_vs_sut_cpu`. That is the exact failure ADR-0016 forbids:
  an input nobody measured, recorded as a number.

A running k3d cluster cannot be moved under a different cgroup parent: k3d
exposes no cgroup-parent option, and Docker fixes a container's cgroup at
creation. Recreating the cluster would mean a full re-bring-up (several
hours, and image pulls over a data-capped VPN from this network).

## Decision

1. **Generator:** a persistent systemd slice,
   `/etc/systemd/system/generator.slice`, with `AllowedCPUs=` set to the
   generator's CPUs. On real runs the harness launches every load command
   (primary generators and the wrk2 cross-check) as
   `systemd-run --scope --quiet --collect --slice=generator.slice -- <argv>`
   (`harness.live.generator_argv`). The slice is both what pins the
   generators and what their CPU is read from. It keeps the CPU time of
   scopes that have already exited, which was confirmed on the host before
   relying on it. `systemd-run` against the system manager needs root; the
   campaign runs as root anyway, because RAPL is root-only.
2. **Cluster:** every container labelled `k3d.cluster=<cluster>` is pinned
   with `docker update --cpuset-cpus`. This writes `cpuset.cpus` on the
   container's own cgroup: the kernel cpuset controller, the same mechanism
   as a hand-made host cpuset. It is not a CFS quota (`--cpus`), which is
   what "Docker CPU limits" usually means. The SUT's CPU is the sum over those
   containers' cgroups, resolved on every run from `docker inspect` and
   `/proc/<pid>/cgroup` (`harness.live.resolve_k3d_node_cgroups`), since a
   `docker-<id>.scope` name changes when a container is recreated. k3s moves
   its init process into an `/init` child, so the path is cut back to the
   component that names the container ID.
3. **Whole physical cores.** The two sets must not split an SMT pair. On the
   measurement machine (6 cores, 12 threads, siblings 0/1, 2/3, ...) the
   split is **CPUs 0-3 (two cores) for the generator, 4-11 (four cores) for
   the cluster**.
4. **Preflight checks what is in force**, not what was configured: the
   slice's own `cpuset.cpus`, each running node container's `cpuset.cpus`
   (empty means unpinned and fails), disjointness, and every generator CPU's
   `thread_siblings_list` against the cluster set.
5. **Nothing is recorded as zero.** A CPU delta of zero over a real run is
   `unavailable` ("the work did not run in this cgroup"), as is a SUT set that
   cannot be resolved completely or that includes a cgroup with no process
   anywhere beneath it (`cgroup.events` `populated 0`). A partial sum is never
   reported.

Whether the cited finding (arXiv:2511.03533, UCC 2025) concerns CFS quotas,
cpusets set through Docker, or Docker's networking and storage layers has
**not** been checked against the paper. This ADR relies on the mechanism
argument above, not on that paper. The evaluation text's wording stands as a
caution against quotas.

## Consequences

- Both the generator's and the cluster's CPU are now real readings from
  cgroups that demonstrably contain the work. Live on 26/09/2026: all 198
  processes beneath the three node containers had `Cpus_allowed_list` 4-11,
  and a test process launched through `generator_argv` ran on 0-3 with its
  exit status passed through. That was a functional check, not a
  measurement.
- The cluster pin survives container restarts, but not a cluster recreate.
  After `k3d cluster create`, `setup.sh` must be rerun, and preflight fails
  until it is.
- Host processes outside both sets (dockerd, containerd, sshd, the harness
  itself, `kubectl port-forward`) are not pinned and may run on either set.
  The port-forwards carry the load path, so
  [reproduction.md](../reproduction.md) runs them inside `generator.slice`,
  which charges their CPU to the generator. That is conservative for the
  generator-versus-SUT monitor.
- The cluster now has 8 of the machine's 12 logical CPUs. kubelet may still
  report 12 as node capacity, since it does not read the container's cpuset.
  Nothing in the campaign schedules against CPU requests near capacity, but
  a reader of node capacity should not take it as the cluster's real share.

## Reversal trigger

Revisit if any of these happens:
- the generators saturate their two cores: `generator_cpu_fraction`
  approaches `max_generator_cpu_fraction` in the rehearsal, which calls for a
  3/3 split;
- the cluster is ever recreated for another reason, at which point creating
  it under a dedicated cgroup parent (for example, dockerd's `cgroup-parent`
  pointed at a `k3d.slice` with `AllowedCPUs=`) becomes free and gives one
  SUT cgroup instead of a resolved set;
- the cited paper turns out to show that Docker-set cpusets specifically
  (not quotas) are noise-susceptible.
