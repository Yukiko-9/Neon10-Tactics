from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from neon10_tactics.tactics_optimizer import optimize_stage  # noqa: E402
from neon10_tactics.data_loader import GameDataRepository, load_box_profile  # noqa: E402
from neon10_tactics.path_timeline import flatten_spawn_events, get_frost_aura_zones  # noqa: E402
from neon10_tactics.risk_analyzer import analyze_copilot, run_static_checks  # noqa: E402


class TestChapter5Calibration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.repo = GameDataRepository(cache_dir=ROOT / "data")
        cls.box = load_box_profile(ROOT / "box" / "my_box.json")

    def test_5_7_data_and_coords(self) -> None:
        stage = self.repo.load_stage("main_05-07")
        self.assertEqual(stage.width, 12)
        self.assertEqual(stage.height, 8)
        events = flatten_spawn_events(stage, self.repo)
        self.assertEqual(len(events), 91)

        # Verify key MAA tiles against ground truth from Arknights 5-7
        self.assertIn(stage.get_tile(2, 4).buildable_type, ("RANGED", "ALL"))
        self.assertIn(stage.get_tile(6, 4).buildable_type, ("RANGED", "ALL"))
        self.assertIn(stage.get_tile(2, 6).buildable_type, ("RANGED", "ALL"))
        self.assertIn(stage.get_tile(5, 5).buildable_type, ("RANGED", "ALL"))
        self.assertIn(stage.get_tile(1, 2).buildable_type, ("MELEE", "ALL"))
        self.assertIn(stage.get_tile(2, 2).buildable_type, ("MELEE", "ALL"))
        self.assertIn(stage.get_tile(1, 5).buildable_type, ("MELEE", "ALL"))
        self.assertIn(stage.get_tile(2, 5).buildable_type, ("MELEE", "ALL"))

        # Frost drones hover at (5,5), (5,1), (2,3) for 220s
        zones = get_frost_aura_zones(events, until_time=60.0)
        coords = {(round(z[0]), round(z[1])) for z in zones}
        self.assertIn((5, 5), coords)
        self.assertIn((5, 1), coords)
        self.assertIn((2, 3), coords)

    def test_5_6_aggro_counterexample(self) -> None:
        stage = self.repo.load_stage("main_05-06")
        bad_copilot = {
            "stage_name": "main_05-06",
            "doc": {"title": "5-6 反例: 安比尔[5,4]最后部署脱离奶网"},
            "opers": [
                {"name": "德克萨斯", "skill_usage": 1},
                {"name": "棘刺", "skill_usage": 1},
                {"name": "絮雨", "skill_usage": 1},
                {"name": "安比尔", "skill_usage": 1},
            ],
            "actions": [
                {"type": "Deploy", "name": "德克萨斯", "location": [2, 3], "direction": "Right"},
                {"type": "Deploy", "name": "棘刺", "location": [3, 5], "direction": "Up"},
                {"type": "Deploy", "name": "絮雨", "location": [1, 5], "direction": "Right"},
                {"type": "Deploy", "name": "安比尔", "location": [5, 4], "direction": "Left"},
                {"type": "SkillDaemon"},
            ],
        }
        findings = run_static_checks(stage, bad_copilot, self.box, self.repo)
        codes = {f.code for f in findings}
        self.assertIn("LAST_DEPLOY_AGGRO_EXPOSED", codes)

    def test_5_7_jammer_and_frost_detection(self) -> None:
        stage = self.repo.load_stage("main_05-07")
        bad_jammer = {
            "stage_name": "main_05-07",
            "doc": {"title": "5-7 反例: 40费干扰装置卡轴 + 医疗踩(5,5)寒霜光环"},
            "opers": [
                {"name": "德克萨斯", "skill_usage": 1},
                {"name": "末药", "skill_usage": 1},
            ],
            "actions": [
                {"type": "Deploy", "name": "德克萨斯", "location": [2, 2], "direction": "Right"},
                {"type": "Deploy", "name": "末药", "location": [5, 5], "direction": "Left"},
                {"type": "Deploy", "name": "干扰装置", "location": [3, 3], "direction": "Up"},
                {"type": "SkillDaemon"},
            ],
        }
        findings = run_static_checks(stage, bad_jammer, self.box, self.repo)
        codes = {f.code for f in findings}
        self.assertIn("JAMMER_BEFORE_DAEMON", codes)
        self.assertIn("FROST_AURA", codes)

    def test_5_7_tactics_analysis_runs_cleanly(self) -> None:
        copilot = json.loads(
            (ROOT / "copilots" / "5-7_tactics_v4.json").read_text(encoding="utf-8")
        )
        rep = analyze_copilot("main_05-07", copilot, self.box, self.repo)
        self.assertIsNotNone(rep.normal_sim)
        self.assertEqual(rep.normal_sim.total_enemies, 91)
        # Verify our simulator runs end-to-end and outputs meaningful score/events
        self.assertGreaterEqual(rep.safety_score, 0)
        self.assertLessEqual(rep.safety_score, 100)

    def test_v02_enemy_and_operator_calibration(self) -> None:
        stage = self.repo.load_stage("main_05-07")
        lazer = self.repo.get_enemy_stats("enemy_1041_lazerd", stage)
        self.assertAlmostEqual(lazer.range_radius, 1.8, places=2)
        self.assertTrue(lazer.is_ranged)
        self.assertTrue(lazer.is_arts_attack)
        self.assertTrue(lazer.is_fly)

        frost = self.repo.get_enemy_stats("enemy_1042_frostd", stage)
        self.assertTrue(frost.is_frost_drone)
        self.assertAlmostEqual(frost.frost_aura_radius, 2.5, places=2)
        self.assertAlmostEqual(frost.frost_aspd_debuff, 0.5, places=2)

        thorns = self.repo.get_operator_stats("棘刺", self.box.get("棘刺"))
        self.assertEqual(thorns.permanent_after_uses, 2)
        self.assertAlmostEqual(thorns.skill_atk_mult, 1.6, places=2)
        self.assertTrue(thorns.extra_range_offsets)

        myrrh = self.repo.get_operator_stats("末药", self.box.get("末药"))
        self.assertEqual(myrrh.heal_targets, 2)

        lapuma = self.repo.get_operator_stats("羽毛笔", self.box.get("羽毛笔"))
        self.assertTrue(lapuma.is_unhealable)
        self.assertEqual(lapuma.skill_hit_count, 2)

    def test_v02_optimizer_exports_legal_copilot(self) -> None:
        best, top5, md = optimize_stage(
            "main_05-08",
            self.box,
            self.repo,
            num_candidates=12,
            seed=7,
            top_k_pess=3,
        )
        self.assertTrue(top5)
        self.assertIn("Top-5 候选阵容排行榜", md)
        for op in best.copilot.get("opers", []):
            self.assertNotIn("skill", op)

    def test_v03_sequential_fragments_and_bosses(self) -> None:
        st57 = self.repo.load_stage("main_05-07")
        ev57 = flatten_spawn_events(st57, self.repo)
        self.assertGreaterEqual(ev57[-1].spawn_time, 170.0)
        self.assertLessEqual(ev57[-1].spawn_time, 200.0)

        st59 = self.repo.load_stage("main_05-09")
        ev59 = flatten_spawn_events(st59, self.repo)
        self.assertGreaterEqual(ev59[-1].spawn_time, 180.0)
        self.assertLessEqual(ev59[-1].spawn_time, 210.0)

        st510 = self.repo.load_stage("main_05-10")
        ev510 = flatten_spawn_events(st510, self.repo)
        self.assertEqual(len(ev510), 73)
        self.assertGreaterEqual(ev510[-1].spawn_time, 300.0)

        mephi = self.repo.get_enemy_stats("enemy_1507_mephi", st510)
        self.assertTrue(mephi.is_mephisto)
        self.assertEqual(mephi.apply_way, "NONE")

        faust = self.repo.get_enemy_stats("enemy_1508_faust", st510)
        self.assertTrue(faust.is_faust)
        self.assertAlmostEqual(faust.faust_invincible_dur, 150.0, places=1)
        self.assertAlmostEqual(faust.faust_crit_interval, 17.0, places=1)
        self.assertAlmostEqual(faust.faust_crit_mult, 2.0, places=1)

        zom = self.repo.get_enemy_stats("enemy_1044_zomstr", st510)
        self.assertAlmostEqual(zom.hp_recovery_per_sec, 200.0, places=1)

        # Ensure SpeedUp is strictly after all Deploy actions in generated copilot
        best, _, _ = optimize_stage("main_05-09", self.box, self.repo, num_candidates=12, seed=3, top_k_pess=3)
        actions = best.copilot.get("actions", [])
        last_deploy_idx = max(i for i, a in enumerate(actions) if a.get("type") == "Deploy")
        speed_idx = next(i for i, a in enumerate(actions) if a.get("type") == "SpeedUp")
        self.assertGreater(speed_idx, last_deploy_idx)

        # Ensure 5-9 has 4 permanent non-hidden trap_007_ballis traps
        toks59 = (st59.raw.get("predefines") or {}).get("tokenInsts") or []
        ballis59 = [
            t for t in toks59
            if (t.get("inst") or {}).get("characterKey") == "trap_007_ballis" and not t.get("hidden", False)
        ]
        self.assertEqual(len(ballis59), 4)

    def test_v04_realism_calibration(self) -> None:
        from neon10_tactics.sim_engine import run_simulation

        st = self.repo.load_stage("main_06-05")
        # 1) Redeploy CD blocks immediate redeploy & escalates 2nd deploy cost (1.5x)
        cop_cd = {
            "stage_name": "main_06-05",
            "opers": [{"name": "缄默德克萨斯", "skill_usage": 0}],
            "actions": [
                {"type": "Deploy", "name": "缄默德克萨斯", "location": [5, 3], "direction": "Up"},
                {"type": "Retreat", "name": "缄默德克萨斯", "location": [5, 3]},
                {"type": "Deploy", "name": "缄默德克萨斯", "location": [5, 3], "direction": "Up"},
            ],
        }
        res_cd = run_simulation(st, cop_cd, self.box, self.repo, mode="normal", max_time=80.0)
        dep_events = [e for e in res_cd.timeline if e.category == "DEPLOY"]
        self.assertEqual(len(dep_events), 2)
        self.assertGreaterEqual(dep_events[1].time - dep_events[0].time, 16.0)
        self.assertIn("耗费 15", dep_events[1].message)

        # 2) SpeedUp scales post_delay by 2.0x in game time
        cop_spd = {
            "stage_name": "main_06-05",
            "opers": [
                {"name": "德克萨斯", "skill_usage": 1},
                {"name": "缄默德克萨斯", "skill_usage": 0},
            ],
            "actions": [
                {"type": "SpeedUp"},
                {"type": "Deploy", "name": "德克萨斯", "location": [6, 3], "direction": "Left", "post_delay": 5000},
                {"type": "Deploy", "name": "缄默德克萨斯", "location": [5, 3], "direction": "Up"},
            ],
        }
        res_spd = run_simulation(st, cop_spd, self.box, self.repo, mode="normal", max_time=60.0)
        deps_spd = [e for e in res_spd.timeline if e.category == "DEPLOY"]
        self.assertEqual(len(deps_spd), 2)
        self.assertGreaterEqual(deps_spd[1].time - deps_spd[0].time, 9.8)

        # 3) Therapist medic far-tile trait & global sniper range flag
        wh = self.repo.get_operator_stats("絮雨", self.box.get("絮雨"))
        self.assertEqual(wh.sub_profession, "healer")
        amb = self.repo.get_operator_stats("安比尔", self.box.get("安比尔"))
        self.assertTrue(amb.is_global_skill_range)

        # 4) Verify KILLS_DRIFT triggers on real 6-5v5 copilot (6-kill drop blocked behind 22-cost La Pluma)
        cop_v5 = json.loads((ROOT / "copilots" / "6-5_tactics_v5.json").read_text(encoding="utf-8"))
        res_drift = run_simulation(st, cop_v5, self.box, self.repo, mode="normal", max_time=300.0)
        self.assertTrue(any(w.category == "KILLS_DRIFT" for w in res_drift.warnings))


if __name__ == "__main__":
    unittest.main()
