"""Injectable command execution: every external tool invocation goes through
:class:`CommandRunner`.

No cluster tools exist in the environment this harness was built in -- no
``k3d``/``kind``, ``kubectl``, ``k6``, ``wrk2``, ``emqtt-bench``, ``tc``,
``ping``, ``iperf3``, ``perf`` or ``ipmitool``. Every place in this package
that would otherwise shell out to one of those tools instead calls
``CommandRunner.run(...)``, so the whole pipeline can be driven end-to-end by
:class:`DryRunRunner` here, with no real process ever spawned, and every
result it produces is a synthetic value carrying its own label saying so
(never a bare invented number).

:class:`SubprocessRunner` is the real implementation, for a machine that
does have those tools. No offline test exercises it -- there is nothing here
to exercise it against -- though it has been driven live once, against the
netem injector's own script, which is genuinely absent ``tc`` and so returned
a genuine 127 (ADR-0018). See ``harness/__init__.py`` for the plain statement
of what this package has and has not been run against.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Mapping, Protocol, Sequence

__all__ = [
    "CommandRunner",
    "CompletedCommand",
    "DryRunRunner",
    "ScriptedResponse",
    "SubprocessRunner",
]


@dataclass(frozen=True)
class CompletedCommand:
    """The result of one command invocation, real or recorded."""

    returncode: int
    stdout: str
    stderr: str
    duration_s: float


class CommandRunner(Protocol):
    """Anything that can run (or record) an external command."""

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float | None = None,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
    ) -> CompletedCommand: ...


@dataclass
class SubprocessRunner:
    """Real command execution via ``subprocess.run``.

    Not used anywhere in this repository's tests: there is no cluster tool
    installed to run for real in this environment. Kept small and
    dependency-free so that a machine which *does* have k3d/k6/tc/etc. can
    use it as a drop-in replacement for :class:`DryRunRunner` with no other
    code change, per the one-abstraction constraint this module exists to
    satisfy.
    """

    clock: Callable[[], float] = time.monotonic

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float | None = None,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
    ) -> CompletedCommand:
        start = self.clock()
        try:
            completed = subprocess.run(
                list(argv),
                timeout=timeout,
                env=dict(env) if env is not None else None,
                cwd=cwd,
                capture_output=True,
                text=True,
                check=False,
            )
            duration = self.clock() - start
            return CompletedCommand(
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
                duration_s=duration,
            )
        except subprocess.TimeoutExpired as exc:
            duration = self.clock() - start
            stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            return CompletedCommand(
                returncode=124, stdout=stdout, stderr=stderr + "\n[timed out]", duration_s=duration
            )
        except FileNotFoundError as exc:
            duration = self.clock() - start
            return CompletedCommand(returncode=127, stdout="", stderr=str(exc), duration_s=duration)


@dataclass(frozen=True)
class ScriptedResponse:
    """A canned response for one matched command, for :class:`DryRunRunner`."""

    returncode: int = 0
    stdout: str = ""
    stderr: str = ""
    duration_s: float = 0.0


def _default_synthetic_stdout(argv: Sequence[str]) -> str:
    """The fallback payload for an unscripted command: valid JSON, clearly
    labelled, never a bare invented number."""
    return json.dumps(
        {
            "synthetic": True,
            "note": "DryRunRunner: no real command was executed; this payload is a placeholder",
            "argv": list(argv),
        }
    )


@dataclass
class DryRunRunner:
    """Records every invocation; never spawns a process.

    ``scripts`` maps a substring of the space-joined ``argv`` to either a
    :class:`ScriptedResponse` or a callable ``(argv) -> ScriptedResponse``,
    for tests that need specific canned output (e.g. a k6 summary JSON
    payload, or a Prometheus range-query response). The first matching key
    (in insertion order) wins. Every call, matched or not, is appended to
    :attr:`calls` so tests can assert on what the harness *attempted to do*.
    Unmatched commands get :func:`_default_synthetic_stdout`.
    """

    scripts: dict[str, ScriptedResponse | Callable[[Sequence[str]], ScriptedResponse]] = field(
        default_factory=dict
    )
    calls: list[dict] = field(default_factory=list)
    clock: Callable[[], float] = time.monotonic
    # `run.py` drives the primary load generators, and the injection thread
    # alongside them, through ONE runner concurrently (ADR-0018). `list.append`
    # happens to be atomic in CPython, but relying on that is relying on an
    # implementation detail to keep a test fixture's records complete.
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float | None = None,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
    ) -> CompletedCommand:
        argv_list = list(argv)
        with self._lock:
            self.calls.append(
                {"argv": argv_list, "timeout": timeout, "env": dict(env) if env else None, "cwd": cwd}
            )
        joined = " ".join(argv_list)
        for key, value in self.scripts.items():
            if key in joined:
                response = value(argv_list) if callable(value) else value
                return CompletedCommand(
                    returncode=response.returncode,
                    stdout=response.stdout,
                    stderr=response.stderr,
                    duration_s=response.duration_s,
                )
        return CompletedCommand(returncode=0, stdout=_default_synthetic_stdout(argv_list), stderr="", duration_s=0.0)

    def calls_matching(self, fragment: str) -> list[dict]:
        return [call for call in self.calls if fragment in " ".join(call["argv"])]
