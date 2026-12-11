"""The environment manifest: what it records, and that it is written only
when something changed."""

from __future__ import annotations

import json

from campaign import environment


def _fake(kubectl_pods: dict):
    def run(argv):
        joined = " ".join(argv)
        if "get pods -A -o json" in joined:
            return 0, json.dumps(kubectl_pods), ""
        if joined.startswith("docker ps"):
            return 0, "k3d-x-server-0\n", ""
        if "CpusetCpus" in joined:
            return 0, "4-11\n", ""
        if "AllowedCPUs" in joined:
            return 0, "0-3\n", ""
        if "command -v" in joined:
            return 1, "", "not found"
        return 0, "v1\n", ""
    files = {
        "/proc/cpuinfo": "processor\t: 0\nmodel name\t: Test CPU\nmicrocode\t: 0x2c\nprocessor\t: 1\n",
        "/proc/sys/kernel/random/boot_id": "boot-a\n",
        "/sys/class/dmi/id/bios_version": "1.2\n",
    }
    return run, files.get


def test_records_images_by_digest_pinning_and_a_missing_tool_as_none(tmp_path) -> None:
    pods = {"items": [{"status": {"containerStatuses": [
        {"image": "ghcr.io/x/y:0.1", "imageID": "ghcr.io/x/y@sha256:aa"},
        {"image": "ghcr.io/x/y:0.1", "imageID": "ghcr.io/x/y@sha256:aa"},
    ]}}]}
    run, read = _fake(pods)
    manifest = environment.collect(kubectl=["kubectl"], run=run, read_text=read, repo_root=tmp_path)
    assert manifest["images"] == [{"image": "ghcr.io/x/y:0.1", "image_id": "ghcr.io/x/y@sha256:aa"}]
    assert manifest["isolation"] == {"generator_slice_allowed_cpus": "0-3", "k3d_node_cpusets": {"k3d-x-server-0": "4-11"}}
    assert manifest["host"]["cpu"] == {"logical_cpus": 2, "model name": "Test CPU", "microcode": "0x2c"}
    assert manifest["host"]["firmware"]["bios_version"] == "1.2"
    assert manifest["host"]["firmware"]["bios_date"] is None
    assert manifest["tools"]["k6"] == {"path": None, "sha256": None, "version": "v1"}


def test_a_failed_git_probe_is_unknown_not_clean(tmp_path) -> None:
    # As root against a checkout another user owns, git refuses every command;
    # the base campaign's manifests recorded that as git_dirty: False.
    run, read = _fake({"items": []})

    def refusing_git(argv):
        if argv[0] == "git":
            return 128, "", "fatal: detected dubious ownership in repository"
        return run(argv)

    manifest = environment.collect(kubectl=["kubectl"], run=refusing_git, read_text=read, repo_root=tmp_path)
    assert manifest["code"]["git_sha"] is None
    assert manifest["code"]["git_dirty"] is None


def test_a_clean_and_a_dirty_checkout_are_told_apart(tmp_path) -> None:
    run, read = _fake({"items": []})
    for porcelain, expected in (("", False), (" M src/x.py\n", True)):
        def git(argv, porcelain=porcelain):
            if argv[0] == "git" and "status" in argv:
                return 0, porcelain, ""
            return run(argv)
        manifest = environment.collect(kubectl=["kubectl"], run=git, read_text=read, repo_root=tmp_path)
        assert manifest["code"]["git_dirty"] is expected


def test_written_only_when_something_other_than_the_boot_changed(tmp_path) -> None:
    base = {"host": {"boot_id": "a", "kernel": "7.0"}, "images": []}
    first = environment.write_if_changed(tmp_path, base, now=lambda: 0.0)
    assert first is not None
    rebooted = {"host": {"boot_id": "b", "kernel": "7.0"}, "images": []}
    assert environment.write_if_changed(tmp_path, rebooted, now=lambda: 60.0) is None
    updated = {"host": {"boot_id": "b", "kernel": "7.1"}, "images": []}
    second = environment.write_if_changed(tmp_path, updated, now=lambda: 120.0)
    assert second is not None and second != first
    assert json.loads(second.read_text())["host"]["kernel"] == "7.1"
