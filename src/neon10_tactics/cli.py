from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from .data_loader import GameDataRepository, load_box_profile
from .dual_optimizer import dual_optimize_stage
from .external_verifier import ExternalVerifier, resolve_bridge_dir
from .path_timeline import flatten_spawn_events, get_frost_aura_zones
from .risk_analyzer import analyze_copilot
from .tactics_optimizer import optimize_stage


def inspect_stage(stage_name: str, repo: GameDataRepository) -> str:
    stage = repo.load_stage(stage_name)
    events = flatten_spawn_events(stage, repo)
    frost = get_frost_aura_zones(events, until_time=120.0)
    cnt = Counter(e.enemy.name for e in events)
    first_by_type: dict[str, tuple[float, float]] = {}
    for e in events:
        if e.enemy.name not in first_by_type:
            first_by_type[e.enemy.name] = (e.spawn_time, e.spawn_time + e.total_travel_time)

    lines = [
        f"# 关卡情报速览 · `{stage_name}`",
        "",
        f"- 地图尺寸：`{stage.width} × {stage.height}`（MAA 左上原点坐标）",
        f"- 初始费用 / 上限 / 回费间隔：`{stage.initial_cost}` / `{stage.max_cost}` / `{stage.cost_increase_time}s`",
        f"- 部署上限 / 蓝门血量：`{stage.character_limit}` / `{stage.max_life_point}`",
        f"- 敌方总数：**`{len(events)}`**",
        "",
        "## ASCII 地图（`G`=近战可布 `H`=高台可布 `f`=不可布地面 `#`=不可布高台 `S`=红门 `E`=蓝门 `X`=禁区）",
        "",
        "```text",
        stage.to_ascii(),
        "```",
        "",
        "## 敌方兵种与首只时间表",
        "",
        "| 敌人 | 数量 | HP | ATK | DEF | RES | 移速 | 飞行 | 首出时间 | 无拦截抵门 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    seen = set()
    for e in events:
        n = e.enemy.name
        if n in seen:
            continue
        seen.add(n)
        st, ar = first_by_type[n]
        lines.append(
            f"| {n} | {cnt[n]} | {int(e.enemy.max_hp)} | {int(e.enemy.atk)} | "
            f"{int(e.enemy.defense)} | {e.enemy.res:.0f} | {e.enemy.move_speed} | "
            f"{'是' if e.enemy.is_fly else '否'} | {st:.1f}s | {ar:.1f}s |"
        )
    if frost:
        lines.extend(["", "## 寒霜无人机减攻速光环区（半径 2.2 格）", ""])
        for fx, fy, t0, t1 in frost:
            lines.append(f"- `({int(fx)}, {int(fy)})` 悬停 `{t0:.0f}s ~ {t1:.0f}s`")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    p = argparse.ArgumentParser(description="Neon10-Tactics offline Arknights pre-flight analyzer")
    p.add_argument("--inspect-stage", default="", help="Stage name like main_05-08")
    p.add_argument("--optimize-stage", default="", help="Auto-search optimal copilot for stage like main_05-07")
    p.add_argument("--candidates", type=int, default=180, help="Candidate count for --optimize-stage")
    p.add_argument("--rounds", type=int, default=5, help="Evolution rounds for dual-engine optimizer")
    p.add_argument("--workers", type=int, default=0, help="Parallel Node verifier workers (0 = auto)")
    p.add_argument("--seed", type=int, default=10, help="RNG seed for --optimize-stage")
    p.add_argument("--seed-copilot", default="", help="Optional seed copilot JSON for local mutation")
    p.add_argument("--fixed-squad", action="store_true", help="Restrict optimizer to operators in seed copilot")
    p.add_argument("--aue-bridge", default="", help="Optional external 30fps verifier bridge directory (or NEON10_AUE_BRIDGE)")
    p.add_argument("--robust", action="store_true", help="Run 5-profile hard perturbation robustness gate")
    p.add_argument("--strict", action="store_true", help="Include extra -2_kill_drift perturbation gate (6 profiles)")
    p.add_argument("--out-json", default="", help="Output path for optimal MaaCore v6.0.0 copilot JSON")
    p.add_argument("--stage", default="", help="Stage name for copilot check")
    p.add_argument("--copilot", default="", help="Path to MAA Copilot JSON")
    p.add_argument("--box", default="", help="Path to operator box JSON")
    p.add_argument("--out-md", default="", help="Optional markdown report output path")
    args = p.parse_args()

    repo = GameDataRepository()
    bridge_dir = resolve_bridge_dir(args.aue_bridge)
    if (args.robust or args.strict) and bridge_dir is None:
        p.error("--robust / --strict require --aue-bridge (or NEON10_AUE_BRIDGE env var)")
        return 2
    exit_code = 0

    if args.inspect_stage:
        md = inspect_stage(args.inspect_stage, repo)
    elif args.optimize_stage and args.box:
        box = load_box_profile(args.box)
        seed_cop = None
        if args.seed_copilot:
            seed_cop = json.loads(Path(args.seed_copilot).read_text(encoding="utf-8"))

        if bridge_dir is not None:
            verifier = ExternalVerifier(bridge_dir, box_path=args.box)
            best, _top5, md = dual_optimize_stage(
                args.optimize_stage,
                box,
                repo,
                verifier,
                num_candidates=args.candidates,
                rounds=args.rounds,
                seed=args.seed,
                seed_copilot=seed_cop,
                fixed_squad=args.fixed_squad,
                strict=args.strict,
                workers=(args.workers if args.workers > 0 else None),
            )
            print(f"ROBUSTNESS_SCORE={best.robustness_passed}/{best.robustness_total}")
            if (args.robust or args.strict) and best.robust and not best.robust.all_passed:
                exit_code = 1
        else:
            best, _top5, md = optimize_stage(
                args.optimize_stage,
                box,
                repo,
                num_candidates=args.candidates,
                seed=args.seed,
                seed_copilot=seed_cop,
            )

        if args.out_json:
            oj = Path(args.out_json)
            oj.parent.mkdir(parents=True, exist_ok=True)
            oj.write_text(json.dumps(best.copilot, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"WROTE_COPILOT={args.out_json}")
    elif args.stage and args.copilot and args.box:
        copilot = json.loads(Path(args.copilot).read_text(encoding="utf-8"))
        box = load_box_profile(args.box)
        report = analyze_copilot(args.stage, copilot, box, repo)
        md = report.to_markdown()
        if bridge_dir is not None:
            verifier = ExternalVerifier(bridge_dir, box_path=args.box)
            if args.robust or args.strict:
                rob = verifier.verify_robust(args.stage, args.copilot, strict=args.strict)
                md = md + "\n" + rob.to_markdown()
                print(f"ROBUSTNESS_SCORE={rob.passed_count}/{rob.total_count}")
                if not rob.all_passed:
                    exit_code = 1
            else:
                out = verifier.verify_single(args.stage, args.copilot)
                md = md + (
                    f"\n## 3. 外部 30fps 确定性引擎验收\n\n"
                    f"- 结果：`{out.result}` · 蓝门血量：`{out.life_cur}/{out.life_max}` · "
                    f"击杀：`{out.kills}/{out.total_enemies}` · 阵亡：`{len(out.deaths)}`\n"
                )
                if not out.passed:
                    exit_code = 1
    else:
        p.error("Provide --inspect-stage OR (--optimize-stage, --box) OR (--stage, --copilot, --box)")
        return 2

    if args.out_md:
        out_p = Path(args.out_md)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(md, encoding="utf-8")
        print(f"WROTE_REPORT={args.out_md}")
    print(md)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
