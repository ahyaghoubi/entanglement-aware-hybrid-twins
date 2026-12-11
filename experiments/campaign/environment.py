"""Record the measurement environment the campaign actually ran in.

The thesis has to say exactly what produced its numbers: the machine, its
firmware, kernel and microcode, the tool binaries, every container image by
digest, the CPU pinning and the code. Collected by ``campaign.resume`` each
time it hands over to the harness, and written to
``<out>/_campaign/environment-<stamp>.json`` only when something differs
from the latest manifest, so a reboot that changed nothing adds nothing, and
one that changed something (a kernel update, a re-pulled image) leaves a
dated record of it. Nothing here is a measurement. Standard library only
(ADR-0013). Every probe that fails is recorded as ``None`` with its error,
never guessed (ADR-0016's rule, applied to provenance).
"""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Sequence

Run = Callable[[Sequence[str]], "tuple[int, str, str]"]
ReadText = Callable[[str], "str | None"]

REPO_ROOT = Path(__file__).resolve().parents[2]
DMI_FIELDS = ("sys_vendor", "product_name", "board_vendor", "board_name", "bios_vendor", "bios_version", "bios_date")


def _run(argv: Sequence[str]) -> tuple[int, str, str]:
    try:
        done = subprocess.run(list(argv), capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "", str(exc)
    return done.returncode, done.stdout, done.stderr


def _read_text(path: str) -> str | None:
    try:
        return Path(path).read_text()
    except OSError:
        return None


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _probe(run: Run, argv: Sequence[str]) -> dict[str, Any]:
    code, out, err = run(argv)
    if code != 0:
        return {"value": None, "error": (err or out).strip()[-300:] or f"exit {code}"}
    return {"value": out.strip()}


def _cpuinfo(read_text: ReadText) -> dict[str, Any]:
    text = read_text("/proc/cpuinfo") or ""
    fields: dict[str, str] = {}
    logical = 0
    for line in text.splitlines():
        key, _, value = line.partition(":")
        key = key.strip()
        if key == "processor":
            logical += 1
        if key in ("model name", "microcode", "cpu family", "model", "stepping") and key not in fields:
            fields[key] = value.strip()
    return {"logical_cpus": logical or None, **fields}


def _tool(run: Run, name: str, version_argv: Sequence[str]) -> dict[str, Any]:
    where = _probe(run, ["sh", "-c", f"command -v {name}"])
    path = where.get("value")
    return {
        "path": path,
        "sha256": _sha256(Path(path)) if path else None,
        "version": _probe(run, version_argv).get("value"),
    }


def _images(run: Run, kubectl: Sequence[str]) -> list[dict[str, str]] | None:
    code, out, _ = run([*kubectl, "get", "pods", "-A", "-o", "json"])
    if code != 0:
        return None
    seen: dict[tuple[str, str], dict[str, str]] = {}
    for pod in json.loads(out).get("items", []):
        for status in (pod.get("status", {}).get("initContainerStatuses") or []) + (
            pod.get("status", {}).get("containerStatuses") or []
        ):
            key = (status.get("image", ""), status.get("imageID", ""))
            seen.setdefault(key, {"image": key[0], "image_id": key[1]})
    return sorted(seen.values(), key=lambda entry: (entry["image"], entry["image_id"]))


def collect(
    *,
    kubectl: Sequence[str],
    k3d_cluster: str = "ktwin-thesis",
    rapl_path: str = "/sys/class/powercap/intel-rapl:0",
    run: Run = _run,
    read_text: ReadText = _read_text,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    first = lambda text: (text or "").strip() or None
    os_release = dict(
        line.split("=", 1) for line in (read_text("/etc/os-release") or "").splitlines() if "=" in line
    )
    nodes = _probe(run, ["docker", "ps", "--filter", f"label=k3d.cluster={k3d_cluster}", "--format", "{{.Names}}"])
    cpusets = {}
    for name in (nodes.get("value") or "").split():
        cpusets[name] = _probe(run, ["docker", "inspect", "-f", "{{.HostConfig.CpusetCpus}}", name]).get("value")
    patches = sorted((repo_root / "src" / "operator_patch").glob("*.patch"))
    # safe.directory: this runs as root against a checkout softwarelab owns,
    # which git refuses outright; campaign 1's manifests all lack a SHA for
    # that reason. Both probes only read.
    git = ["git", "-c", "safe.directory=*", "-C", str(repo_root)]
    git_sha = _probe(run, [*git, "rev-parse", "HEAD"]).get("value")
    dirty = _probe(run, [*git, "status", "--porcelain", "--untracked-files=no"])
    return {
        "host": {
            "hostname": platform.node(),
            "boot_id": first(read_text("/proc/sys/kernel/random/boot_id")),
            "os": os_release.get("PRETTY_NAME", "").strip('"') or None,
            "kernel": platform.release(),
            "cpu": _cpuinfo(read_text),
            "memory_total": next(
                (line.split(":", 1)[1].strip() for line in (read_text("/proc/meminfo") or "").splitlines()
                 if line.startswith("MemTotal")), None,
            ),
            "firmware": {field: first(read_text(f"/sys/class/dmi/id/{field}")) for field in DMI_FIELDS},
            "governor": first(read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")),
            "no_turbo": first(read_text("/sys/devices/system/cpu/intel_pstate/no_turbo")),
            "rapl_max_energy_range_uj": first(read_text(f"{rapl_path}/max_energy_range_uj")),
        },
        "isolation": {
            "generator_slice_allowed_cpus": _probe(
                run, ["systemctl", "show", "generator.slice", "-p", "AllowedCPUs", "--value"]
            ).get("value"),
            "k3d_node_cpusets": cpusets,
        },
        "tools": {
            "python": platform.python_version(),
            "docker": _probe(run, ["docker", "version", "--format", "{{.Server.Version}}"]).get("value"),
            "k3d": _probe(run, ["k3d", "version"]).get("value"),
            "kubernetes_server": _probe(run, [*kubectl, "version", "-o", "json"]).get("value"),
            "k6": _tool(run, "k6", ["k6", "version"]),
            "wrk2": _tool(run, "wrk2", ["sh", "-c", "wrk2 -v 2>&1 | head -1"]),
        },
        "images": _images(run, kubectl),
        "code": {
            "git_sha": git_sha,
            # A failed probe is {"value": None}: unknown, never "clean" (ADR-0016).
            "git_dirty": None if dirty.get("value") is None else bool(dirty["value"]),
            "operator_patches": {patch.name: _sha256(patch) for patch in patches},
        },
    }


def write_if_changed(out_dir: Path, manifest: dict[str, Any], *, now: Callable[[], float] = time.time) -> Path | None:
    """Write the manifest unless it matches the latest one; return its path.
    The boot ID is left out of the comparison: a reboot on its own is
    already in every run record (fidelity.host), and is not an environment
    change."""
    campaign = out_dir / "_campaign"
    campaign.mkdir(parents=True, exist_ok=True)

    def comparable(document: dict[str, Any]) -> dict[str, Any]:
        stripped = json.loads(json.dumps(document))
        stripped.get("host", {}).pop("boot_id", None)
        stripped.pop("captured_at", None)
        return stripped

    existing = sorted(campaign.glob("environment-*.json"))
    if existing:
        try:
            if comparable(json.loads(existing[-1].read_text())) == comparable(manifest):
                return None
        except ValueError:
            pass
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now()))
    path = campaign / f"environment-{stamp}.json"
    path.write_text(json.dumps({"captured_at": stamp, **manifest}, indent=2, sort_keys=True) + "\n")
    return path
