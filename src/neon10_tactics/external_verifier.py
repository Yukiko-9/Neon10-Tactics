from __future__ import annotations

import json
import os
import queue
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def default_worker_count() -> int:
    return min(6, max(1, (os.cpu_count() or 2) - 1))


def resolve_bridge_dir(cli_arg: str = "") -> Path | None:
    """Resolve optional external 30fps verifier bridge directory (MIT-clean adapter)."""
    raw = (cli_arg or "").strip() or os.environ.get("NEON10_AUE_BRIDGE", "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


@dataclass
class ExternalSimOutcome:
    profile: str
    passed: bool
    result: str
    life_cur: int
    life_max: int
    kills: int
    total_enemies: int
    time_sec: float
    deaths: list[dict[str, Any]] = field(default_factory=list)
    min_op_hp_ratio: float = 1.0
    elapsed_ms: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any], profile: str = "baseline") -> ExternalSimOutcome:
        life_cur = int(data.get("lifeCur", 0))
        life_max = int(data.get("lifeMax", 0))
        if life_max == 0 and isinstance(data.get("life"), str) and "/" in data["life"]:
            parts = data["life"].split("/", 1)
            life_cur = int(parts[0])
            life_max = int(parts[1])
        result = str(data.get("result", "UNKNOWN"))
        passed = bool(data.get("ok")) if "ok" in data else (result == "WIN" and life_cur == life_max and life_max > 0)
        return cls(
            profile=str(data.get("profile", profile)),
            passed=passed,
            result=result,
            life_cur=life_cur,
            life_max=life_max,
            kills=int(data.get("kills", 0)),
            total_enemies=int(data.get("totalEnemies", 0)),
            time_sec=float(data.get("timeSec", 0.0)),
            deaths=list(data.get("deaths", [])),
            min_op_hp_ratio=float(data.get("minOpHpRatio", 1.0)),
            elapsed_ms=float(data.get("elapsedMs", 0.0)),
            raw=data,
        )


@dataclass
class RobustnessReport:
    stage_slug: str
    copilot_file: str
    passed_count: int
    total_count: int
    all_passed: bool
    total_deaths: int
    profiles: list[ExternalSimOutcome] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RobustnessReport:
        profiles = [
            ExternalSimOutcome.from_dict(p, profile=str(p.get("profile", f"p{i}")))
            for i, p in enumerate(data.get("profiles", []))
        ]
        passed_count = int(data.get("passed", sum(1 for p in profiles if p.passed)))
        total_count = int(data.get("total", len(profiles)))
        return cls(
            stage_slug=str(data.get("stageSlug", "")),
            copilot_file=str(data.get("copilotFile", "")),
            passed_count=passed_count,
            total_count=total_count,
            all_passed=bool(data.get("allPassed", passed_count == total_count and total_count > 0)),
            total_deaths=int(data.get("totalDeaths", sum(len(p.deaths) for p in profiles))),
            profiles=profiles,
        )

    def to_markdown(self) -> str:
        badge = "PASS" if self.all_passed else "FAIL"
        lines = [
            f"## 3. 外部 30fps 确定性引擎硬核鲁棒性验收（`{self.passed_count}/{self.total_count}` {badge}）",
            "",
            f"- 关卡：`{self.stage_slug}` · 总阵亡次数（跨扰动）：`{self.total_deaths}`",
            "",
            "| 扰动剖面 | 结果 | 蓝门血量 | 击杀 | 耗时 | 阵亡 | 最低血线 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for p in self.profiles:
            icon = "✅ PASS" if p.passed else "❌ FAIL"
            death_str = "0" if not p.deaths else f"{len(p.deaths)} (" + ", ".join(
                f"{d.get('op')}@{d.get('t')}s" for d in p.deaths[:4]
            ) + (")" if len(p.deaths) <= 4 else ", ...)")
            lines.append(
                f"| `{p.profile}` | {icon} (`{p.result}`) | {p.life_cur}/{p.life_max} | "
                f"{p.kills}/{p.total_enemies} | {p.time_sec:.1f}s | {death_str} | {int(p.min_op_hp_ratio * 100)}% |"
            )
        lines.append("")
        return "\n".join(lines)


class BatchVerifierSession:
    """Context manager wrapping an external verifier CLI running in warm NDJSON `--batch` mode."""

    def __init__(
        self,
        cmd: list[str],
        cwd: Path,
        stage_slug: str,
    ) -> None:
        self._cmd = cmd
        self._cwd = cwd
        self._stage_slug = stage_slug
        self._proc: subprocess.Popen[str] | None = None
        self._next_id = 0
        self._healthy = False

    def __enter__(self) -> BatchVerifierSession:
        self._proc = subprocess.Popen(
            self._cmd,
            cwd=str(self._cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._healthy = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._healthy = False
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        finally:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    @property
    def is_healthy(self) -> bool:
        return self._healthy and self._proc is not None and self._proc.poll() is None

    def _request(self, copilot: dict[str, Any], mode: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            raise RuntimeError("BatchVerifierSession is not open")
        req_id = self._next_id
        self._next_id += 1
        safe_opts = {k: v for k, v in (opts or {}).items() if k != "verbose"}
        payload = {"id": req_id, "copilot": copilot, "mode": mode, "opts": safe_opts}
        try:
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()
            line = self._proc.stdout.readline()
            if not line:
                self._healthy = False
                raise RuntimeError("Batch verifier exited unexpectedly")
            resp = json.loads(line)
        except Exception:
            self._healthy = False
            raise
        if resp.get("id") != req_id:
            self._healthy = False
            raise RuntimeError(f"Batch verifier response id mismatch: expected {req_id}, got {resp.get('id')}")
        if not resp.get("ok"):
            raise RuntimeError(f"Batch verifier error for id={req_id}: {resp.get('error')}")
        return resp["data"]

    def verify_single(self, copilot: dict[str, Any], opts: dict[str, Any] | None = None) -> ExternalSimOutcome:
        data = self._request(copilot, mode="single", opts=opts)
        return ExternalSimOutcome.from_dict(data, profile="baseline")

    def verify_robust(self, copilot: dict[str, Any], strict: bool = False) -> RobustnessReport:
        data = self._request(copilot, mode="strict" if strict else "robust")
        return RobustnessReport.from_dict(data)

    def eval_many(
        self,
        items: list[dict[str, Any]],
        *,
        mode: str = "single",
        opts: dict[str, Any] | None = None,
    ) -> list[ExternalSimOutcome | RobustnessReport]:
        if mode == "single":
            return [self.verify_single(cop, opts=opts) for cop in items]
        strict = mode == "strict"
        return [self.verify_robust(cop, strict=strict) for cop in items]


class ParallelBatchVerifierSession:
    """Thread-safe pool of warm NDJSON `--batch` worker subprocesses for multi-core speedup."""

    def __init__(
        self,
        cmd: list[str],
        cwd: Path,
        stage_slug: str,
        workers: int,
    ) -> None:
        self._cmd = cmd
        self._cwd = cwd
        self._stage_slug = stage_slug
        self.workers = max(1, int(workers))
        self._sessions: list[BatchVerifierSession] = []
        self._pool: queue.Queue[BatchVerifierSession] = queue.Queue()
        self._executor: ThreadPoolExecutor | None = None
        self._open = False

    def __enter__(self) -> ParallelBatchVerifierSession:
        try:
            for _ in range(self.workers):
                sess = BatchVerifierSession(cmd=self._cmd, cwd=self._cwd, stage_slug=self._stage_slug)
                sess.__enter__()
                self._sessions.append(sess)
                self._pool.put(sess)
            self._executor = ThreadPoolExecutor(max_workers=self.workers)
            self._open = True
        except Exception:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._open = False
        if self._executor is not None:
            self._executor.shutdown(wait=True)
            self._executor = None
        while self._sessions:
            sess = self._sessions.pop()
            try:
                sess.__exit__(exc_type, exc, tb)
            except Exception:
                pass
        while not self._pool.empty():
            try:
                self._pool.get_nowait()
            except queue.Empty:
                break

    def _borrow_and_run(self, fn: Any) -> Any:
        if not self._open:
            raise RuntimeError("ParallelBatchVerifierSession is not open")
        sess = self._pool.get()
        replace = False
        try:
            return fn(sess)
        except Exception:
            if not sess.is_healthy:
                replace = True
            raise
        finally:
            if replace:
                try:
                    sess.__exit__(None, None, None)
                except Exception:
                    pass
                if self._open:
                    fresh = BatchVerifierSession(cmd=self._cmd, cwd=self._cwd, stage_slug=self._stage_slug)
                    fresh.__enter__()
                    self._sessions.append(fresh)
                    self._pool.put(fresh)
            elif self._open:
                self._pool.put(sess)

    def verify_single(self, copilot: dict[str, Any], opts: dict[str, Any] | None = None) -> ExternalSimOutcome:
        return self._borrow_and_run(lambda s: s.verify_single(copilot, opts=opts))

    def verify_robust(self, copilot: dict[str, Any], strict: bool = False) -> RobustnessReport:
        return self._borrow_and_run(lambda s: s.verify_robust(copilot, strict=strict))

    def eval_many(
        self,
        items: list[dict[str, Any]],
        *,
        mode: str = "single",
        opts: dict[str, Any] | None = None,
    ) -> list[ExternalSimOutcome | RobustnessReport]:
        if not self._open or self._executor is None:
            raise RuntimeError("ParallelBatchVerifierSession is not open")
        if not items:
            return []
        if len(items) == 1 or self.workers == 1:
            if mode == "single":
                return [self.verify_single(items[0], opts=opts)]
            return [self.verify_robust(items[0], strict=(mode == "strict"))]

        strict = mode == "strict"

        def _run_one(cop: dict[str, Any]) -> ExternalSimOutcome | RobustnessReport:
            if mode == "single":
                return self.verify_single(cop, opts=opts)
            return self.verify_robust(cop, strict=strict)

        return list(self._executor.map(_run_one, items))


class ExternalVerifier:
    """Optional subprocess client for an external deterministic 30fps verifier CLI."""

    def __init__(
        self,
        bridge_dir: Path | str,
        box_path: Path | str | None = None,
        node_bin: str = "node",
    ) -> None:
        self.bridge_dir = Path(bridge_dir).expanduser().resolve()
        self.loader_path = self.bridge_dir / "aue_loader.mjs"
        self.cli_path = self.bridge_dir / "verify_cli.mjs"
        self.box_path = Path(box_path).expanduser().resolve() if box_path else None
        self.node_bin = node_bin
        if not self.loader_path.is_file() or not self.cli_path.is_file():
            raise FileNotFoundError(
                f"External verifier scripts not found in {self.bridge_dir} "
                f"(expected aue_loader.mjs and verify_cli.mjs)"
            )

    def _base_cmd(self) -> list[str]:
        return [
            self.node_bin,
            "--import",
            self.loader_path.as_uri(),
            str(self.cli_path),
        ]

    def _box_args(self) -> list[str]:
        return ["--box", str(self.box_path)] if self.box_path else []

    def verify_single(
        self,
        stage_slug: str,
        copilot_path: Path | str,
        *,
        verbose: bool = False,
    ) -> ExternalSimOutcome:
        cmd = [*self._base_cmd(), stage_slug, str(Path(copilot_path).resolve()), *self._box_args()]
        if verbose:
            cmd.append("--verbose")
        proc = subprocess.run(
            cmd,
            cwd=str(self.bridge_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        raw_out = proc.stdout.strip()
        start = raw_out.find("{")
        if start < 0:
            raise RuntimeError(f"External verifier returned no JSON (rc={proc.returncode}): {proc.stderr.strip()}")
        data = json.loads(raw_out[start:])
        return ExternalSimOutcome.from_dict(data, profile="baseline")

    def verify_robust(
        self,
        stage_slug: str,
        copilot_path: Path | str,
        *,
        strict: bool = False,
    ) -> RobustnessReport:
        cmd = [
            *self._base_cmd(),
            stage_slug,
            str(Path(copilot_path).resolve()),
            "--robust",
            "--json",
            *self._box_args(),
        ]
        if strict:
            cmd.append("--strict")
        proc = subprocess.run(
            cmd,
            cwd=str(self.bridge_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        raw_out = proc.stdout.strip()
        start = raw_out.find("{")
        if start < 0:
            raise RuntimeError(f"External robust verifier returned no JSON (rc={proc.returncode}): {proc.stderr.strip()}")
        data = json.loads(raw_out[start:])
        return RobustnessReport.from_dict(data)

    def open_batch(
        self,
        stage_slug: str,
        workers: int | None = None,
    ) -> BatchVerifierSession | ParallelBatchVerifierSession:
        n_workers = default_worker_count() if (workers is None or workers <= 0) else int(workers)
        cmd = [*self._base_cmd(), "--batch", stage_slug, *self._box_args()]
        if n_workers > 1:
            return ParallelBatchVerifierSession(
                cmd=cmd,
                cwd=self.bridge_dir,
                stage_slug=stage_slug,
                workers=n_workers,
            )
        return BatchVerifierSession(cmd=cmd, cwd=self.bridge_dir, stage_slug=stage_slug)
