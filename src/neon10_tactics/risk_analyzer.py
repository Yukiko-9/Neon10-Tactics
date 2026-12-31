from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .data_loader import (
    DEFAULT_FROST_AURA_RADIUS,
    GameDataRepository,
    StageData,
    rotate_range,
)
from .path_timeline import flatten_spawn_events, get_frost_aura_zones
from .sim_engine import SimResult, run_simulation


@dataclass
class StaticFinding:
    severity: str  # ERROR / WARN / INFO
    code: str
    message: str


@dataclass
class PreflightReport:
    stage_name: str
    copilot_title: str
    safety_score: int
    static_findings: list[StaticFinding] = field(default_factory=list)
    normal_sim: SimResult | None = None
    pessimistic_sim: SimResult | None = None

    def to_markdown(self) -> str:
        lines = [
            f"# Neon10-Tactics 战前离线体检报告 · `{self.stage_name}`",
            "",
            f"- **作业标题**：{self.copilot_title}",
            f"- **综合安全分（Safety Score）**：**`{self.safety_score} / 100`**",
            "",
            "## 1. 7 项静态硬检",
            "",
        ]
        if not self.static_findings:
            lines.append("- ✅ 全部静态检查通过，无明显低级风险。")
        else:
            for f in self.static_findings:
                icon = "❌" if f.severity == "ERROR" else ("⚠️" if f.severity == "WARN" else "ℹ️")
                lines.append(f"- {icon} **`[{f.code}]`** {f.message}")
        lines.extend(["", "## 2. 确定性沙盘推演对比（`dt=0.2s`）", ""])
        lines.append("| 模式 | 结果 | 击杀 | 蓝门血量 | 耗时 | 最低干员血线 | 阵亡数 | 漏怪数 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for sim in (self.normal_sim, self.pessimistic_sim):
            if not sim:
                continue
            res = "✅ PASS" if sim.passed else "❌ FAIL"
            lines.append(
                f"| `{sim.mode}` | {res} | {sim.kills}/{sim.total_enemies} | "
                f"{sim.life_point}/{sim.max_life_point} | {sim.duration}s | "
                f"{int(sim.min_op_hp_ratio * 100)}% | {len(sim.deaths)} | {len(sim.leaks)} |"
            )
        if self.normal_sim and (self.normal_sim.deaths or self.normal_sim.leaks or self.normal_sim.warnings):
            lines.extend(["", "### 关键风险事件（Normal 推演）", ""])
            for ev in [*self.normal_sim.warnings[:5], *self.normal_sim.deaths[:5], *self.normal_sim.leaks[:5]]:
                lines.append(f"- `t={ev.time:.1f}s` **`[{ev.category}]`** {ev.message}")
        lines.append("")
        return "\n".join(lines)


def run_static_checks(
    stage: StageData,
    copilot: dict[str, Any],
    box: dict[str, dict[str, Any]],
    repo: GameDataRepository,
) -> list[StaticFinding]:
    findings: list[StaticFinding] = []
    spawns = flatten_spawn_events(stage, repo)
    frost_zones = get_frost_aura_zones(spawns, until_time=120.0)

    # 1) Check `skill` quick-detection pitfall in `opers`
    for op in copilot.get("opers", []):
        if "skill" in op:
            findings.append(
                StaticFinding(
                    "WARN",
                    "SKILL_FIELD",
                    f"干员 `{op.get('name')}` 含 `skill={op.get('skill')}` 字段，真机易触发 `Skill X not found in quick detection`，建议预先配好技能后省略该字段。",
                )
            )

    # 1b) Check story fixed-squad lock (e.g., main_06-06)
    opts = stage.raw.get("options") or {}
    predef_cards = (stage.raw.get("predefines") or {}).get("characterCards") or []
    if opts.get("isTrainingLevel") and not opts.get("isPredefinedCardsSelectable") and predef_cards:
        repo.ensure_tables()
        char_table = repo._char_table or {}
        allowed_names: set[str] = set()
        for card in predef_cards:
            ck = (card.get("inst") or {}).get("characterKey")
            if ck and ck in char_table:
                allowed_names.add(str(char_table[ck].get("name", ck)))
        tokens = {"干扰装置", "桑特拉", "机械辅助装置"}
        used_names = {str(op.get("name", "")) for op in copilot.get("opers", []) if op.get("name")}
        used_names |= {
            str(act.get("name", ""))
            for act in copilot.get("actions", [])
            if str(act.get("type", "")) == "Deploy" and act.get("name")
        }
        bad_names = sorted(n for n in used_names if n not in allowed_names and n not in tokens)
        if bad_names:
            findings.append(
                StaticFinding(
                    "ERROR",
                    "FIXED_SQUAD_MISMATCH",
                    f"本关为剧情固定编队关卡（isTrainingLevel=True, isPredefinedCardsSelectable=False），作业中包含非预设干员：{', '.join(bad_names)}；仅允许使用剧情预设干员。",
                )
            )

    # 2) Track deployed tiles, medic coverage, deploy limit, 40-DP jammer trap, Frost aura, unhealable
    deploys: list[tuple[str, int, int, str, int, set[tuple[int, int]]]] = []
    seen_skill_daemon = False
    order = 0
    for act in copilot.get("actions", []):
        atype = str(act.get("type", ""))
        if atype == "SkillDaemon":
            seen_skill_daemon = True
            continue
        if atype != "Deploy":
            continue
        name = str(act.get("name", ""))
        loc = act.get("location", [0, 0])
        x, y = int(loc[0]), int(loc[1])
        direction = str(act.get("direction", "Right"))

        if name == "干扰装置" and not seen_skill_daemon:
            findings.append(
                StaticFinding(
                    "ERROR",
                    "JAMMER_BEFORE_DAEMON",
                    f"40 费干扰装置 `[{x},{y}]` 放在 `SkillDaemon` 之前，易导致 MaaCore 卡死等费不开技能。",
                )
            )
            continue
        if name in ("干扰装置", "桑特拉", "机械辅助装置"):
            continue

        tile = stage.get_tile(x, y)
        if not tile:
            findings.append(StaticFinding("ERROR", "OOB_TILE", f"干员 `{name}` 坐标 `[{x},{y}]` 越界。"))
            continue

        try:
            st = repo.get_operator_stats(name, box.get(name))
        except KeyError:
            findings.append(StaticFinding("WARN", "UNKNOWN_OP", f"干员 `{name}` 未在角色表中找到。"))
            continue

        # Tile buildable check
        if st.position == "MELEE" and tile.buildable_type not in ("MELEE", "ALL"):
            findings.append(
                StaticFinding(
                    "ERROR",
                    "ILLEGAL_MELEE_TILE",
                    f"近战干员 `{name}` 不可部署在 `[{x},{y}]` (tile={tile.tile_key}, buildable={tile.buildable_type})。",
                )
            )
        if st.position == "RANGED" and tile.buildable_type not in ("RANGED", "ALL"):
            findings.append(
                StaticFinding(
                    "ERROR",
                    "ILLEGAL_RANGED_TILE",
                    f"高台干员 `{name}` 不可部署在 `[{x},{y}]` (tile={tile.tile_key}, buildable={tile.buildable_type})。",
                )
            )

        # Frost aura warning
        for fx, fy, t0, t1 in frost_zones:
            if math.hypot(x - fx, y - fy) <= DEFAULT_FROST_AURA_RADIUS:
                sev = "WARN" if not st.is_medic else "ERROR"
                findings.append(
                    StaticFinding(
                        sev,
                        "FROST_AURA",
                        f"`{name}` 部署于 `[{x},{y}]`，正处于寒霜无人机 `({int(fx)},{int(fy)})` 减攻速光环内（悬停 {t0:.0f}~{t1:.0f}s，-50% 攻速）。",
                    )
                )
                break

        # Unhealable warning
        if st.is_unhealable:
            findings.append(
                StaticFinding(
                    "INFO",
                    "UNHEALABLE_OP",
                    f"`{name}` 为不可被友方治疗干员（自回机制），请勿指望医疗为其保血。",
                )
            )

        order += 1
        rot = rotate_range(st.range_offsets, direction)
        rtiles = {(x + dx, y + dy) for dx, dy in rot}
        deploys.append((name, x, y, direction, order, rtiles))

    # 3) Deployment limit check
    if len(deploys) > stage.character_limit:
        findings.append(
            StaticFinding(
                "WARN",
                "DEPLOY_LIMIT_CHECK",
                f"累计部署干员 {len(deploys)} 名 > 关卡上限 {stage.character_limit} 名（如含撤退替换可忽略）。",
            )
        )

    # 4) Last-deployed ranged operator aggro vs Medic coverage check
    medic_tiles: set[tuple[int, int]] = set()
    for name, x, y, direction, order, rtiles in deploys:
        try:
            st = repo.get_operator_stats(name, box.get(name))
            if st.is_medic:
                medic_tiles |= rtiles
        except KeyError:
            pass

    if deploys:
        last_name, lx, ly, ldir, lorder, _ = deploys[-1]
        try:
            lst = repo.get_operator_stats(last_name, box.get(last_name))
            if lst.position == "RANGED" and not lst.is_medic and (lx, ly) not in medic_tiles:
                findings.append(
                    StaticFinding(
                        "ERROR",
                        "LAST_DEPLOY_AGGRO_EXPOSED",
                        f"最后部署的脆皮高台 `{last_name}` `[{lx},{ly}]` 将承受最高远程仇恨，但**脱离全部医疗覆盖网**！",
                    )
                )
        except KeyError:
            pass

    # 5) Check high-risk ranged/arts drone waves
    arts_drones = sum(1 for e in spawns if e.enemy.is_fly and e.enemy.is_arts_attack)
    if arts_drones >= 6 and not medic_tiles:
        findings.append(
            StaticFinding(
                "ERROR",
                "NO_MEDIC_VS_ARTS_DRONES",
                f"本关存在 {arts_drones} 架法术攻击飞行单位，但阵容**没有部署任何医疗干员**！",
            )
        )

    # 6) Check Faust 2000-ATK physical critical shot against last deployed operator
    has_faust = any(e.enemy.is_faust for e in spawns)
    if has_faust and deploys:
        last_name, lx, ly, ldir, lorder, _ = deploys[-1]
        try:
            lst = repo.get_operator_stats(last_name, box.get(last_name))
            crit_dmg = max(100.0, 2000.0 - lst.defense)
            if lst.max_hp <= crit_dmg or lst.is_unhealable or (lx, ly) not in medic_tiles:
                findings.append(
                    StaticFinding(
                        "ERROR",
                        "FAUST_CRIT_LETHAL",
                        f"浮士德关卡中最后部署干员 `{last_name}` `[{lx},{ly}]` 难以稳吃 2000 物理紫箭（预计掉血 {int(crit_dmg)}，上限 HP {int(lst.max_hp)}，自回不可奶={lst.is_unhealable}，是否在奶网={(lx, ly) in medic_tiles}）。",
                    )
                )
        except KeyError:
            pass

    return findings


def analyze_copilot(
    stage_name: str,
    copilot: dict[str, Any],
    box: dict[str, dict[str, Any]],
    repo: GameDataRepository | None = None,
) -> PreflightReport:
    repo = repo or GameDataRepository()
    stage = repo.load_stage(stage_name)
    static_findings = run_static_checks(stage, copilot, box, repo)
    normal = run_simulation(stage, copilot, box, repo, mode="normal")
    pessimistic = run_simulation(stage, copilot, box, repo, mode="pessimistic")

    score = 100
    for f in static_findings:
        if f.severity == "ERROR":
            score -= 18
        elif f.severity == "WARN":
            score -= 6
    if not normal.passed:
        score -= 35
    else:
        score += 0
    if not pessimistic.passed:
        score -= 15
    score -= min(20, len(normal.deaths) * 5 + len(normal.leaks) * 10)
    score = max(0, min(100, score))

    return PreflightReport(
        stage_name=stage_name,
        copilot_title=str(copilot.get("doc", {}).get("title", stage_name)),
        safety_score=score,
        static_findings=static_findings,
        normal_sim=normal,
        pessimistic_sim=pessimistic,
    )
