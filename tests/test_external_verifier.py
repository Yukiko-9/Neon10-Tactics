from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from neon10_tactics.data_loader import GameDataRepository, load_box_profile
from neon10_tactics.dual_optimizer import _sort_tail_blocks, dual_optimize_stage
from neon10_tactics.external_verifier import (
    BatchVerifierSession,
    ExternalSimOutcome,
    ExternalVerifier,
    ParallelBatchVerifierSession,
    RobustnessReport,
    resolve_bridge_dir,
)
from neon10_tactics.risk_analyzer import run_static_checks


class _FakeBatchSession:
    def __init__(self, passed_count: int = 5) -> None:
        self._passed_count = passed_count

    def __enter__(self) -> _FakeBatchSession:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def verify_single(self, copilot, opts=None) -> ExternalSimOutcome:
        return ExternalSimOutcome(
            profile="baseline",
            passed=True,
            result="WIN",
            life_cur=3,
            life_max=3,
            kills=42,
            total_enemies=42,
            time_sec=210.0,
            deaths=[],
        )

    def verify_robust(self, copilot, strict: bool = False) -> RobustnessReport:
        total = 6 if strict else 5
        passed = min(self._passed_count, total)
        profiles = [
            ExternalSimOutcome(
                profile=f"p{i}",
                passed=i < passed,
                result="WIN" if i < passed else "LOSE",
                life_cur=3 if i < passed else 0,
                life_max=3,
                kills=42 if i < passed else 35,
                total_enemies=42,
                time_sec=210.0,
                deaths=[] if i < passed else [{"t": 150.0, "op": "羽毛笔", "pos": [7, 3]}],
            )
            for i in range(total)
        ]
        return RobustnessReport(
            stage_slug="main_06-05",
            copilot_file="inline",
            passed_count=passed,
            total_count=total,
            all_passed=(passed == total),
            total_deaths=sum(len(p.deaths) for p in profiles),
            profiles=profiles,
        )


    def eval_many(self, items, *, mode: str = "single", opts=None):
        if mode == "single":
            return [self.verify_single(c, opts=opts) for c in items]
        return [self.verify_robust(c, strict=(mode == "strict")) for c in items]


class _FakeVerifier:
    def __init__(self, passed_count: int = 5) -> None:
        self._passed_count = passed_count

    def open_batch(self, stage_slug: str, workers: int | None = None) -> _FakeBatchSession:
        return _FakeBatchSession(self._passed_count)


class ExternalVerifierTests(unittest.TestCase):
    def test_resolve_bridge_dir_env_and_cli(self) -> None:
        with patch.dict("os.environ", {"NEON10_AUE_BRIDGE": "D:/some/bridge"}, clear=False):
            self.assertEqual(resolve_bridge_dir(), Path("D:/some/bridge").resolve())
            self.assertEqual(resolve_bridge_dir("D:/cli/bridge"), Path("D:/cli/bridge").resolve())

    def test_verify_single_and_robust_mocked(self) -> None:
        with patch.object(Path, "is_file", return_value=True):
            v = ExternalVerifier("D:/fake_bridge")

        single_json = {
            "result": "WIN",
            "lifeCur": 3,
            "lifeMax": 3,
            "kills": 42,
            "totalEnemies": 42,
            "timeSec": 200.5,
            "deaths": [],
            "minOpHpRatio": 0.45,
            "elapsedMs": 120.0,
        }
        robust_json = {
            "stageSlug": "main_06-05",
            "copilotFile": "test.json",
            "passed": 5,
            "total": 5,
            "allPassed": True,
            "totalDeaths": 0,
            "profiles": [
                {"profile": "baseline", "ok": True, "result": "WIN", "lifeCur": 3, "lifeMax": 3, "kills": 42, "totalEnemies": 42, "timeSec": 200.5, "deaths": []},
            ],
        }
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=json.dumps(single_json), stderr="")
            out = v.verify_single("main_06-05", "D:/fake/c.json")
            self.assertTrue(out.passed)
            self.assertEqual(out.life_cur, 3)

            mock_run.return_value = MagicMock(returncode=0, stdout=json.dumps(robust_json), stderr="")
            rep = v.verify_robust("main_06-05", "D:/fake/c.json")
            self.assertTrue(rep.all_passed)
            self.assertIn("5/5", rep.to_markdown())

    def test_batch_session_ndjson_roundtrip(self) -> None:
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        mock_proc.stdout.readline.return_value = json.dumps({
            "id": 0,
            "ok": True,
            "data": {"result": "WIN", "lifeCur": 3, "lifeMax": 3, "kills": 10, "totalEnemies": 10, "timeSec": 80.0, "deaths": []},
        }) + "\n"
        with patch("subprocess.Popen", return_value=mock_proc):
            with BatchVerifierSession(["node"], Path("."), "main_06-05") as sess:
                out = sess.verify_single({"opers": [], "actions": []})
                self.assertTrue(out.passed)
                self.assertEqual(out.kills, 10)
        mock_proc.stdin.close.assert_called_once()

    def test_dual_optimizer_invariants_with_fake_verifier(self) -> None:
        repo = GameDataRepository()
        box_path = Path(__file__).resolve().parents[1] / "box" / "my_box.json"
        seed_path = Path(__file__).resolve().parents[1] / "copilots" / "6-5_tactics_v7.json"
        box = load_box_profile(str(box_path))
        seed_cop = json.loads(seed_path.read_text(encoding="utf-8"))
        best, top5, md = dual_optimize_stage(
            "main_06-05",
            box,
            repo,
            _FakeVerifier(passed_count=5),  # type: ignore[arg-type]
            num_candidates=16,
            rounds=2,
            seed=7,
            seed_copilot=seed_cop,
            fixed_squad=True,
        )
        self.assertEqual(best.copilot["minimum_required"], "v6.0.0")
        self.assertEqual(best.copilot["actions"][-1]["type"], "SkillDaemon")
        for op in best.copilot["opers"]:
            self.assertNotIn("skill", op)
        self.assertEqual(best.robustness_passed, 5)
        self.assertTrue(len(top5) >= 1)
        self.assertIn("5/5", md)

    def test_sort_tail_blocks_ascending_and_capped(self) -> None:
        raw_tail = [
            {"type": "Deploy", "name": "缄默德克萨斯", "location": [4, 3], "direction": "Up", "kills": 45},
            {"type": "Retreat", "name": "缄默德克萨斯", "location": [4, 3]},
            {"type": "Deploy", "name": "缄默德克萨斯", "location": [5, 3], "direction": "Up", "kills": 12},
            {"type": "Retreat", "name": "缄默德克萨斯", "location": [5, 3]},
            {"type": "Deploy", "name": "德克萨斯", "location": [6, 3], "direction": "Left", "kills": 40},
        ]
        sorted_tail = _sort_tail_blocks(raw_tail, max_kills=41)
        kill_seq = [a["kills"] for a in sorted_tail if a.get("type") == "Deploy"]
        self.assertEqual(kill_seq, [12, 40, 41])
        self.assertEqual(sorted_tail[1]["type"], "Retreat")
        self.assertEqual(sorted_tail[4]["type"], "Retreat")

    def test_parallel_batch_eval_many_preserves_order(self) -> None:
        def _make_fake_proc(*_args, **_kwargs):
            proc = MagicMock()
            proc.stdin = MagicMock()
            last_req: dict[str, int] = {"kills": 0}

            def _write(line: str) -> None:
                payload = json.loads(line)
                last_req["kills"] = int(payload["copilot"]["tag"])

            def _readline() -> str:
                return json.dumps({
                    "id": req_seen["id"],
                    "ok": True,
                    "data": {
                        "result": "WIN",
                        "lifeCur": 3,
                        "lifeMax": 3,
                        "kills": last_req["kills"],
                        "totalEnemies": 100,
                        "timeSec": 10.0,
                        "deaths": [],
                    },
                }) + "\n"

            req_seen: dict[str, int] = {"id": 0}
            def _write_with_id(line: str) -> None:
                payload = json.loads(line)
                req_seen["id"] = int(payload["id"])
                last_req["kills"] = int(payload["copilot"]["tag"])

            proc.stdin.write.side_effect = _write_with_id
            proc.stdout.readline.side_effect = _readline
            return proc

        items = [{"tag": i} for i in range(12)]
        with patch("subprocess.Popen", side_effect=_make_fake_proc):
            with ParallelBatchVerifierSession(["node"], Path("."), "main_06-05", workers=4) as sess:
                results = sess.eval_many(items, mode="single")
        self.assertEqual([r.kills for r in results], list(range(12)))

    def test_fixed_squad_stage_rejected(self) -> None:
        repo = GameDataRepository()
        stage = repo.load_stage("main_06-06")
        bad_copilot = {
            "minimum_required": "v6.0.0",
            "stage_name": "main_06-06",
            "opers": [{"name": "桃金娘", "skill_usage": 1}, {"name": "棘刺", "skill_usage": 1}],
            "actions": [
                {"type": "Deploy", "name": "桃金娘", "location": [9, 4], "direction": "Left"},
                {"type": "Deploy", "name": "棘刺", "location": [5, 4], "direction": "Up"},
                {"type": "SkillDaemon"},
            ],
        }
        findings = run_static_checks(stage, bad_copilot, {}, repo)
        self.assertTrue(
            any(f.severity == "ERROR" and f.code == "FIXED_SQUAD_MISMATCH" for f in findings),
            f"Expected FIXED_SQUAD_MISMATCH ERROR, got: {findings}",
        )


if __name__ == "__main__":
    unittest.main()
