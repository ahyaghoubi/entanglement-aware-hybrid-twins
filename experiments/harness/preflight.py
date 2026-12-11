"""Machine-state controls (docs/evaluation.md 'Method & rigour', 'Machine-state
controls'): the checks a campaign must pass before a block is trusted.

Every check is a discrete function returning a :class:`CheckResult` with a
``status`` of ``"pass"``, ``"fail"`` or ``"skipped"`` -- never a bare
boolean, and never silently omitted. All I/O (reading a sysfs file, running
``ping``/``iperf3``, checking for root) goes through :class:`PreflightContext`,
so every check can be driven to its pass, fail *and* skipped path from a
test fixture with no real hardware.

``--report-only`` (:func:`run_all` with ``PreflightContext(report_only=True)``)
short-circuits every check straight to ``"skipped"`` without attempting any
I/O at all.

:class:`PreflightContext`'s *defaults* are test stubs (every read returns
``None``, ``is_root`` is always false, the runner only records argv), so a
bare ``PreflightContext()`` reports every check ``"skipped"`` on any machine.
:func:`main` therefore wires the real hooks (:func:`real_read_text`,
:func:`real_is_root`, :class:`~harness.runner.SubprocessRunner`) unless
``--report-only`` is given. Until 26/09/2026 it did not, and the standalone
preflight had never checked anything anywhere: it passed on the Linux
measurement machine with every check skipped, including a governor file that
was plainly readable.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Callable, Sequence

from . import live
from .runner import CommandRunner, CompletedCommand, DryRunRunner, SubprocessRunner

__all__ = [
    "CheckResult",
    "PreflightContext",
    "PreflightReport",
    "check_cpu_governor",
    "check_cpuset_isolation",
    "check_docker_limits_not_isolation",
    "check_idle_power_baseline",
    "check_netem_calibration",
    "check_page_cache_prewarm",
    "check_rapl_readable_as_root",
    "check_thermal_throttle_counters",
    "check_turbo_disabled",
    "real_is_root",
    "real_read_text",
    "run_all",
]

_STATUSES = ("pass", "fail", "skipped")


def real_read_text(path: str) -> str | None:
    """Best-effort real file read: descriptive host metadata (kernel
    version, governor, ...) is not a fabricated measurement, so this reads
    for real and degrades to ``None`` on any failure -- never raises."""
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return None


def real_is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str  # "pass" | "fail" | "skipped"
    detail: str
    evidence: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in _STATUSES:
            raise ValueError(f"status must be one of {_STATUSES}, got {self.status!r}")


@dataclass(frozen=True)
class PreflightReport:
    checks: tuple[CheckResult, ...]

    @property
    def all_pass_or_skipped(self) -> bool:
        return all(c.status != "fail" for c in self.checks)

    @property
    def any_failed(self) -> bool:
        return any(c.status == "fail" for c in self.checks)

    def to_json(self) -> dict:
        return {
            "checks": [
                {"name": c.name, "status": c.status, "detail": c.detail, "evidence": c.evidence}
                for c in self.checks
            ],
            "all_pass_or_skipped": self.all_pass_or_skipped,
        }


@dataclass
class PreflightContext:
    """Everything a preflight check might need to read, all injectable.

    ``read_text(path)`` returns ``None`` (never raises) when ``path`` is
    unreadable -- missing, permission-denied, or anything else -- which is
    what lets every check degrade to ``"skipped"`` uniformly. ``runner`` is
    used for checks that need a subprocess (``ping``, ``iperf3``).
    ``is_root`` reports effective UID 0. ``idle_power_reader`` returns a
    previously-recorded idle-power baseline in watts, or ``None`` if none has
    been recorded yet for this block. ``netem_target`` is the configured
    (delay_ms, loss_pct) pair to calibrate against, when a degradation
    scenario is in play; ``None`` when the scenario has no netem profile.
    """

    read_text: Callable[[str], str | None] = lambda path: None
    runner: CommandRunner = field(default_factory=DryRunRunner)
    is_root: Callable[[], bool] = lambda: False
    idle_power_reader: Callable[[], float | None] = lambda: None
    netem_target: tuple[float, float] | None = None
    netem_tolerance: float = 0.15  # fractional tolerance on delay and loss
    page_cache_prewarm_evidence: Callable[[], dict | None] = lambda: None
    generator_cgroup_path: str = live.DEFAULT_GENERATOR_CGROUP
    k3d_cluster: str = live.DEFAULT_K3D_CLUSTER
    report_only: bool = False


def _skip(name: str, reason: str) -> CheckResult:
    return CheckResult(name=name, status="skipped", detail=reason, evidence={})


def _report_only_guard(name: str, ctx: PreflightContext) -> CheckResult | None:
    if ctx.report_only:
        return _skip(name, "report-only mode: check not attempted")
    return None


def check_cpu_governor(ctx: PreflightContext) -> CheckResult:
    name = "cpu_governor_performance"
    guard = _report_only_guard(name, ctx)
    if guard is not None:
        return guard
    text = ctx.read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
    if text is None:
        return _skip(name, "scaling_governor sysfs file not readable in this environment")
    governor = text.strip()
    if governor == "performance":
        return CheckResult(name, "pass", "cpu0 governor is 'performance'", {"governor": governor})
    return CheckResult(name, "fail", f"cpu0 governor is {governor!r}, expected 'performance'", {"governor": governor})


def check_turbo_disabled(ctx: PreflightContext) -> CheckResult:
    name = "turbo_disabled"
    guard = _report_only_guard(name, ctx)
    if guard is not None:
        return guard
    # Intel: /sys/devices/system/cpu/intel_pstate/no_turbo == "1" means disabled.
    text = ctx.read_text("/sys/devices/system/cpu/intel_pstate/no_turbo")
    if text is None:
        return _skip(name, "intel_pstate/no_turbo not readable in this environment (not Intel pstate, or no access)")
    value = text.strip()
    if value == "1":
        return CheckResult(name, "pass", "intel_pstate no_turbo=1 (turbo disabled)", {"no_turbo": value})
    return CheckResult(name, "fail", f"intel_pstate no_turbo={value!r}, expected '1'", {"no_turbo": value})


def check_thermal_throttle_counters(ctx: PreflightContext) -> CheckResult:
    """Uses exactly the reader the run-time throttle monitor uses
    (:func:`harness.live.read_throttle_count`), so a pass here means the
    monitor will have a number, over every CPU."""
    name = "thermal_throttle_counters_readable"
    guard = _report_only_guard(name, ctx)
    if guard is not None:
        return guard
    cpus = live.present_cpus(ctx.read_text)
    if cpus is None:
        return _skip(name, "/sys/devices/system/cpu/present not readable in this environment")
    total = live.read_throttle_count(ctx.read_text)
    if total is None:
        return _skip(name, f"core/package throttle counters not readable for all {len(cpus)} present CPUs")
    return CheckResult(
        name, "pass", f"throttle counters readable on {len(cpus)} CPUs, summed total={total}",
        {"cpus": len(cpus), "throttle_count_total": total},
    )


def check_cpuset_isolation(ctx: PreflightContext) -> CheckResult:
    """The generator slice and every k3d node container are each pinned,
    the two CPU sets are disjoint, and no physical core is split between
    them (an SMT sibling shares execution units, so a generator on one
    hyperthread of a core the cluster also uses is not isolated from it).

    Reads what is actually in force -- the slice's own ``cpuset.cpus`` and
    each running container's -- rather than any configuration text, and
    resolves the containers through the same function the run-time CPU
    reading uses (:func:`harness.live.resolve_k3d_node_cgroups`)."""
    name = "cpuset_generator_disjoint_from_cluster"
    guard = _report_only_guard(name, ctx)
    if guard is not None:
        return guard
    generator_cpus = live.read_cpuset_cpus(ctx.read_text, cgroup_path=ctx.generator_cgroup_path)
    if generator_cpus is None:
        if ctx.read_text(f"{ctx.generator_cgroup_path}/cgroup.controllers") is None:
            return _skip(name, f"{ctx.generator_cgroup_path} not present (experiments/configs/cpuset/setup.sh not applied here)")
        return CheckResult(name, "fail", f"{ctx.generator_cgroup_path} exists but is not pinned (cpuset.cpus empty)", {})
    node_cgroups = live.resolve_k3d_node_cgroups(ctx.runner, ctx.read_text, cluster=ctx.k3d_cluster)
    if node_cgroups is None:
        return _skip(name, f"k3d cluster {ctx.k3d_cluster!r} node containers not resolvable (docker or cluster absent)")
    evidence: dict = {"generator_cpus": list(generator_cpus), "cluster_cgroups": {}}
    unpinned: list[str] = []
    cluster_cpus: set[int] = set()
    for path in node_cgroups:
        cpus = live.read_cpuset_cpus(ctx.read_text, cgroup_path=path)
        evidence["cluster_cgroups"][path] = list(cpus) if cpus is not None else None
        if cpus is None:
            unpinned.append(path)
        else:
            cluster_cpus.update(cpus)
    evidence["cluster_cpus"] = sorted(cluster_cpus)
    if unpinned:
        return CheckResult(
            name, "fail",
            f"{len(unpinned)} k3d node container(s) not pinned (cpuset.cpus empty, so every CPU): {unpinned}",
            evidence,
        )
    overlap = set(generator_cpus) & cluster_cpus
    if overlap:
        return CheckResult(
            name, "fail", f"generator and cluster cpusets overlap on CPUs {sorted(overlap)}", evidence
        )
    shared_cores: list[int] = []
    for cpu in generator_cpus:
        siblings = live.parse_cpu_list(
            ctx.read_text(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list")
        )
        if siblings is not None and set(siblings) & cluster_cpus:
            shared_cores.append(cpu)
    if shared_cores:
        return CheckResult(
            name, "fail",
            f"generator CPUs {shared_cores} share a physical core (SMT sibling) with the cluster's cpuset",
            evidence,
        )
    return CheckResult(
        name, "pass",
        f"generator slice on CPUs {list(generator_cpus)}, {len(node_cgroups)} k3d node container(s) "
        f"on {sorted(cluster_cpus)}: disjoint, no shared physical core",
        evidence,
    )


def check_docker_limits_not_isolation(ctx: PreflightContext) -> CheckResult:
    """Explicit check that Docker CPU limits are not relied on as isolation
    (docs/evaluation.md: Docker-mediated isolation is the most
    noise-susceptible, arXiv:2511.03533). Passes only when the host-level
    cpuset check above has actually run and passed; a Docker ``--cpus``/
    ``--cpuset-cpus`` flag alone is deliberately not treated as sufficient
    evidence of isolation, so this check cannot be satisfied by Docker
    configuration text alone.

    The cluster side *is* pinned with ``docker update --cpuset-cpus``, which
    is a real cgroup cpuset rather than a CFS quota (``--cpus``); what makes
    it isolation is that the cpuset check reads each container's cgroup and
    the generator slice's, and checks them against each other and against
    the core topology."""
    name = "docker_cpu_limits_not_relied_on_for_isolation"
    guard = _report_only_guard(name, ctx)
    if guard is not None:
        return guard
    cpuset_result = check_cpuset_isolation(ctx)
    if cpuset_result.status == "pass":
        return CheckResult(
            name, "pass",
            "host-level cpuset isolation is in place; Docker CPU limits are not being relied on alone",
            {"cpuset_check": cpuset_result.status},
        )
    if cpuset_result.status == "fail":
        return CheckResult(
            name, "fail",
            "host-level cpuset isolation failed/absent; Docker CPU limits alone are not a substitute "
            "(arXiv:2511.03533, UCC 2025 -- Docker-mediated isolation is the most noise-susceptible)",
            {"cpuset_check": cpuset_result.status},
        )
    return _skip(name, "cannot assess without the cpuset isolation check (see cpuset_generator_disjoint_from_cluster)")


def _parse_ping_avg_ms(stdout: str) -> float | None:
    match = re.search(r"=\s*[\d.]+/([\d.]+)/", stdout)
    return float(match.group(1)) if match else None


def _parse_ping_loss_pct(stdout: str) -> float | None:
    match = re.search(r"([\d.]+)%\s*packet loss", stdout)
    return float(match.group(1)) if match else None


def check_netem_calibration(ctx: PreflightContext) -> CheckResult:
    """Injected delay/loss verified against configured values via ``ping``
    before the campaign (ADR-0010), tolerance-checked."""
    name = "netem_calibration"
    guard = _report_only_guard(name, ctx)
    if guard is not None:
        return guard
    if ctx.netem_target is None:
        return _skip(name, "no netem profile in play for this scenario")
    configured_delay_ms, configured_loss_pct = ctx.netem_target
    result: CompletedCommand = ctx.runner.run(["ping", "-c", "20", "edge-link"], timeout=30.0)
    if result.returncode not in (0,):
        return _skip(name, f"ping did not run successfully in this environment (returncode={result.returncode})")
    measured_delay = _parse_ping_avg_ms(result.stdout)
    measured_loss = _parse_ping_loss_pct(result.stdout)
    if measured_delay is None or measured_loss is None:
        return _skip(name, "ping output not parseable in this environment")
    delay_ok = abs(measured_delay - configured_delay_ms) <= ctx.netem_tolerance * max(configured_delay_ms, 1e-9)
    loss_ok = abs(measured_loss - configured_loss_pct) <= ctx.netem_tolerance * max(configured_loss_pct, 1e-9) + 0.5
    evidence = {
        "configured_delay_ms": configured_delay_ms, "measured_delay_ms": measured_delay,
        "configured_loss_pct": configured_loss_pct, "measured_loss_pct": measured_loss,
        "tolerance_fraction": ctx.netem_tolerance,
    }
    if delay_ok and loss_ok:
        return CheckResult(name, "pass", "measured delay/loss within tolerance of configured values", evidence)
    return CheckResult(name, "fail", "measured delay/loss outside tolerance of configured values", evidence)


def check_idle_power_baseline(ctx: PreflightContext) -> CheckResult:
    name = "idle_power_baseline_recorded"
    guard = _report_only_guard(name, ctx)
    if guard is not None:
        return guard
    watts = ctx.idle_power_reader()
    if watts is None:
        return _skip(name, "no idle-power baseline supplied (nothing wires idle_power_reader yet)")
    return CheckResult(name, "pass", f"idle-power baseline recorded: {watts:.2f} W", {"idle_power_watts": watts})


def check_page_cache_prewarm(ctx: PreflightContext) -> CheckResult:
    name = "page_cache_prewarm_applied"
    guard = _report_only_guard(name, ctx)
    if guard is not None:
        return guard
    evidence = ctx.page_cache_prewarm_evidence()
    if evidence is None:
        return _skip(name, "no page-cache pre-warm evidence supplied (nothing wires page_cache_prewarm_evidence yet)")
    identical = bool(evidence.get("identical_across_arms"))
    if identical:
        return CheckResult(name, "pass", "page-cache pre-warm applied identically across arms", evidence)
    return CheckResult(name, "fail", "page-cache pre-warm evidence present but not identical across arms", evidence)


def check_rapl_readable_as_root(ctx: PreflightContext) -> CheckResult:
    """RAPL via powercap is root-only since Linux 5.10 (CVE-2020-8694/PLATYPUS)."""
    name = "rapl_readable_as_root"
    guard = _report_only_guard(name, ctx)
    if guard is not None:
        return guard
    if not ctx.is_root():
        return _skip(
            name,
            "not running as root; powercap/RAPL has been root-only since Linux 5.10 "
            "(CVE-2020-8694/PLATYPUS) -- this is expected, not a failure, outside a root shell",
        )
    text = ctx.read_text("/sys/class/powercap/intel-rapl:0/energy_uj")
    if text is None:
        return CheckResult(name, "fail", "running as root but RAPL energy_uj is still not readable", {})
    return CheckResult(name, "pass", "RAPL energy_uj readable as root", {"energy_uj": text.strip()})


_ALL_CHECKS: tuple[Callable[[PreflightContext], CheckResult], ...] = (
    check_cpu_governor,
    check_turbo_disabled,
    check_thermal_throttle_counters,
    check_cpuset_isolation,
    check_docker_limits_not_isolation,
    check_netem_calibration,
    check_idle_power_baseline,
    check_page_cache_prewarm,
    check_rapl_readable_as_root,
)


def run_all(ctx: PreflightContext) -> PreflightReport:
    """Run every check and return a report with all of them present, in
    order, regardless of outcome."""
    return PreflightReport(checks=tuple(check(ctx) for check in _ALL_CHECKS))


def main(argv: Sequence[str] | None = None) -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(
        prog="harness.preflight",
        description="Run the machine-state preflight checks (docs/evaluation.md 'Machine-state controls').",
    )
    parser.add_argument(
        "--report-only", action="store_true",
        help="mark every check skipped-because-unavailable rather than attempting real I/O",
    )
    args = parser.parse_args(argv)
    if args.report_only:
        ctx = PreflightContext(report_only=True)
    else:
        ctx = PreflightContext(read_text=real_read_text, runner=SubprocessRunner(), is_root=real_is_root)
    report = run_all(ctx)
    print(json.dumps(report.to_json(), indent=2))
    return 0 if report.all_pass_or_skipped else 1


if __name__ == "__main__":
    raise SystemExit(main())
