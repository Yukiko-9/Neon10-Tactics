from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .data_loader import (
    DEFAULT_FROST_ASPD_DEBUFF,
    DEFAULT_FROST_AURA_RADIUS,
    GameDataRepository,
    OperatorStats,
    StageData,
    rotate_range,
)
from .path_timeline import SpawnEvent, flatten_spawn_events


@dataclass
class ActiveOperator:
    name: str
    stats: OperatorStats
    x: int
    y: int
    direction: str
    deploy_order: int
    range_tiles: set[tuple[int, int]]
    hp: float
    sp: float
    atk_cd: float = 0.0
    skill_active_left: float = 0.0
    skill_usage: int = 1
    skill_uses_count: int = 0
    permanent_active: bool = False
    blocked_ids: list[int] = field(default_factory=list)
    alive: bool = True
    dp_timer: float = 0.0
    kill_stacks: int = 0
    stun_left: float = 0.0


@dataclass
class ActiveEnemy:
    eid: int
    event: SpawnEvent
    hp: float
    max_hp: float
    atk: float
    defense: float
    res: float
    x: float
    y: float
    travel_t: float = 0.0
    atk_cd: float = 0.0
    stun_left: float = 0.0
    invincible_left: float = 0.0
    crit_cd: float = 17.0
    hit_counter: int = 0
    blocked_by: str | None = None
    alive: bool = True
    leaked: bool = False


@dataclass
class SimEventLog:
    time: float
    severity: str  # INFO / WARN / FATAL
    category: str
    message: str


@dataclass
class SimResult:
    mode: str
    passed: bool
    life_point: int
    max_life_point: int
    kills: int
    total_enemies: int
    duration: float
    min_op_hp_ratio: float
    max_block_overflow: int
    leaks: list[SimEventLog]
    deaths: list[SimEventLog]
    warnings: list[SimEventLog]
    timeline: list[SimEventLog]
    stalled_action: str | None = None
    first_leak_t: float | None = None
    first_death_t: float | None = None
    ranged_deaths: int = 0
    frost_affected_ops: list[str] = field(default_factory=list)


def _advance_pos_along_waypoints(
    wps: list[tuple[float, float, float]], travel_t: float
) -> tuple[float, float]:
    if not wps:
        return (0.0, 0.0)
    if travel_t >= wps[-1][0]:
        return (wps[-1][1], wps[-1][2])
    for i in range(len(wps) - 1):
        t0, x0, y0 = wps[i]
        t1, x1, y1 = wps[i + 1]
        if t0 <= travel_t <= t1:
            if t1 <= t0:
                return (x1, y1)
            r = (travel_t - t0) / (t1 - t0)
            return (x0 + (x1 - x0) * r, y0 + (y1 - y0) * r)
    return (wps[-1][1], wps[-1][2])


def _phys_dmg(atk: float, defense: float) -> float:
    return max(0.05 * atk, atk - defense)


def _arts_dmg(atk: float, res: float) -> float:
    return atk * max(0.05, 1.0 - res / 100.0)


def _calc_op_attack_damage(op: ActiveOperator, en: ActiveEnemy, dps_scale: float) -> float:
    skill_on = op.permanent_active or op.skill_active_left > 0
    atk = op.stats.atk * (op.stats.skill_atk_mult if skill_on else 1.0)
    atk *= dps_scale
    if op.stats.is_arts_attack:
        return _arts_dmg(atk, en.res)
    return _phys_dmg(atk, en.defense)


def _enemy_in_range(en: ActiveEnemy, op: ActiveOperator) -> bool:
    if en.blocked_by == op.name:
        return True
    if op.stats.is_global_skill_range and (op.permanent_active or op.skill_active_left > 0):
        return True
    ex, ey = en.x, en.y
    for tx, ty in op.range_tiles:
        if abs(ex - tx) <= 0.55 and abs(ey - ty) <= 0.55:
            return True
    return False


def run_simulation(
    stage: StageData,
    copilot: dict[str, Any],
    box: dict[str, dict[str, Any]],
    repo: GameDataRepository,
    mode: str = "normal",
    dt: float = 0.2,
    max_time: float = 450.0,
) -> SimResult:
    """Deterministic lightweight Arknights sandbox simulation."""
    if mode == "pessimistic":
        hp_mult, atk_mult, dps_scale = 1.15, 1.10, 0.85
    else:
        hp_mult, atk_mult, dps_scale = 1.00, 1.00, 1.00

    spawns = flatten_spawn_events(stage, repo)
    total_enemies = len(spawns)
    next_spawn_idx = 0

    # Prepare operator stats
    op_usage: dict[str, int] = {}
    for o in copilot.get("opers", []):
        op_usage[str(o["name"])] = int(o.get("skill_usage", 1))
    op_stats_cache: dict[str, OperatorStats] = {}

    def _get_op_stats(name: str) -> OperatorStats | None:
        if name in op_stats_cache:
            return op_stats_cache[name]
        if name in ("干扰装置", "桑特拉", "机械辅助装置"):
            return None
        try:
            st = repo.get_operator_stats(name, box.get(name))
            op_stats_cache[name] = st
            return st
        except KeyError:
            return None

    actions = list(copilot.get("actions", []))
    act_idx = 0
    act_wait_until = 0.0
    speed_mult = 1.0
    skill_daemon = False

    redeploy_ready_t: dict[str, float] = {}
    deploy_counts: dict[str, int] = {}

    dp = float(stage.initial_cost + (2 if "德克萨斯" in op_usage else 0))
    dp_accum = 0.0
    life_point = stage.max_life_point
    kills = 0
    deploy_counter = 0

    active_ops: list[ActiveOperator] = []
    active_enemies: list[ActiveEnemy] = []
    active_jammers: list[tuple[float, float, float]] = []  # (x, y, expire_t)
    # Ballista trap definitions (both immediately active non-hidden & Faust-triggered hidden ones)
    ballista_defs: dict[str, dict[str, Any]] = {}
    active_ballistas: list[dict[str, Any]] = []
    predefines = stage.raw.get("predefines") or {}
    for tok in (predefines.get("tokenInsts") or []):
        char_key = str((tok.get("inst") or {}).get("characterKey", ""))
        alias = str(tok.get("alias") or "")
        if char_key == "trap_007_ballis" or alias.startswith("trap_007_ballis"):
            pos = tok.get("position") or {}
            bx = int(pos.get("col", 0))
            by = stage.height - 1 - int(pos.get("row", 0))
            bdir = str(tok.get("direction", "LEFT")).upper()
            bd = {"x": bx, "y": by, "dir": bdir}
            if alias:
                ballista_defs[alias] = bd
            if not tok.get("hidden", False):
                active_ballistas.append({"x": bx, "y": by, "dir": bdir, "cd": 4.0})
    faust_ballis_phases = (
        (stage.raw.get("branches") or {}).get("faust_ballis", {}).get("phases", [])
    )
    faust_spawn_t: float | None = None
    ballista_phase_idx = 0
    eid_seq = 1
    leaks: list[SimEventLog] = []
    deaths: list[SimEventLog] = []
    warnings: list[SimEventLog] = []
    timeline: list[SimEventLog] = []
    min_op_hp_ratio = 1.0
    max_block_overflow = 0
    stalled_action: str | None = None
    last_action_progress_t = 0.0
    overflow_warned: set[tuple[int, int]] = set()
    first_leak_t: float | None = None
    first_death_t: float | None = None
    ranged_deaths = 0
    frost_affected_set: set[str] = set()

    t = 0.0
    while t <= max_time:
        # 1) Passive DP regen
        dp_accum += dt
        if dp_accum >= stage.cost_increase_time:
            dp = min(float(stage.max_cost), dp + 1.0)
            dp_accum -= stage.cost_increase_time

        # 2) Spawn scheduled enemies
        while next_spawn_idx < total_enemies and spawns[next_spawn_idx].spawn_time <= t:
            ev = spawns[next_spawn_idx]
            next_spawn_idx += 1
            x0, y0 = _advance_pos_along_waypoints(ev.waypoints, 0.0)
            if ev.enemy.is_faust and faust_spawn_t is None:
                faust_spawn_t = t
            active_enemies.append(
                ActiveEnemy(
                    eid=eid_seq,
                    event=ev,
                    hp=ev.enemy.max_hp * hp_mult,
                    max_hp=ev.enemy.max_hp * hp_mult,
                    atk=ev.enemy.atk * atk_mult,
                    defense=ev.enemy.defense,
                    res=ev.enemy.res,
                    x=x0,
                    y=y0,
                    invincible_left=ev.enemy.faust_invincible_dur if ev.enemy.is_faust else 0.0,
                    crit_cd=ev.enemy.faust_crit_interval if ev.enemy.is_faust else 17.0,
                )
            )
            eid_seq += 1

        # 3) Execute Copilot actions sequentially
        while act_idx < len(actions) and t >= act_wait_until:
            act = actions[act_idx]
            atype = str(act.get("type", ""))
            req_kills = int(act.get("kills", 0) or 0)
            req_costs = int(act.get("costs", 0) or 0)
            if kills < req_kills or dp < req_costs:
                if t - last_action_progress_t > 60.0 and not skill_daemon:
                    stalled_action = f"{atype} {act.get('name', '')} (kills>={req_kills}, costs>={req_costs})"
                    warnings.append(
                        SimEventLog(round(t, 1), "FATAL", "STALL", f"动作长时间卡死: {stalled_action}")
                    )
                    act_idx = len(actions)
                break

            if atype == "SpeedUp":
                speed_mult = 2.0
                act_idx += 1
                last_action_progress_t = t
                continue
            if atype == "SkillDaemon":
                skill_daemon = True
                act_idx += 1
                last_action_progress_t = t
                continue
            if atype == "SkillUsage":
                target_name = str(act.get("name", ""))
                su = int(act.get("skill_usage", 1))
                for op in active_ops:
                    if op.name == target_name:
                        op.skill_usage = su
                act_idx += 1
                last_action_progress_t = t
                continue
            if atype == "Retreat":
                target_name = str(act.get("name", ""))
                loc = act.get("location", [-1, -1])
                if req_kills > 0 and kills - req_kills >= 3:
                    warnings.append(
                        SimEventLog(
                            round(t, 1),
                            "WARN",
                            "KILLS_DRIFT",
                            f"Retreat {target_name} 预期 {req_kills} 杀触发，实际漂移至 {kills} 杀（被前置动作/费用/CD阻塞）",
                        )
                    )
                for op in active_ops:
                    if op.alive and op.name == target_name and (op.x, op.y) == (loc[0], loc[1]):
                        op.alive = False
                        redeploy_ready_t[op.name] = t + op.stats.respawn_time
                        for en in active_enemies:
                            if en.blocked_by == op.name:
                                en.blocked_by = None
                        op.blocked_ids.clear()
                        dp = min(float(stage.max_cost), dp + op.stats.cost * 0.5)
                        timeline.append(
                            SimEventLog(
                                round(t, 1),
                                "INFO",
                                "RETREAT",
                                f"撤退 {op.name} [{op.x},{op.y}] (CD {int(op.stats.respawn_time)}s)",
                            )
                        )
                        break
                act_idx += 1
                last_action_progress_t = t
                act_wait_until = t + (float(act.get("post_delay", 0)) / 1000.0) * speed_mult
                continue
            if atype == "Skill":
                target_name = str(act.get("name", ""))
                for op in active_ops:
                    if op.alive and op.name == target_name and op.sp >= op.stats.skill_sp_cost:
                        op.sp = 0.0
                        op.skill_active_left = max(1.0, op.stats.skill_duration)
                        timeline.append(SimEventLog(round(t, 1), "INFO", "SKILL", f"{op.name} 开启技能"))
                        break
                act_idx += 1
                last_action_progress_t = t
                continue
            if atype == "Deploy":
                name = str(act.get("name", ""))
                loc = act.get("location", [0, 0])
                direction = str(act.get("direction", "Right"))
                if name == "干扰装置":
                    if dp < 40.0:
                        if t - last_action_progress_t > 45.0:
                            stalled_action = f"Deploy 干扰装置 [{loc[0]},{loc[1]}] (40费等待超时)"
                            warnings.append(
                                SimEventLog(round(t, 1), "FATAL", "STALL", f"40费干扰装置卡轴: {stalled_action}")
                            )
                            act_idx = len(actions)
                        break
                    dp -= 40.0
                    active_jammers.append((float(loc[0]), float(loc[1]), t + 25.0))
                    act_idx += 1
                    last_action_progress_t = t
                    act_wait_until = t + (float(act.get("post_delay", 0)) / 1000.0) * speed_mult
                    timeline.append(SimEventLog(round(t, 1), "INFO", "DEPLOY", f"部署 干扰装置 [{loc[0]},{loc[1]}] (25s 压制无人机)"))
                    continue
                if name == "桑特拉":
                    if dp < 16.0:
                        break
                    dp -= 16.0
                    act_idx += 1
                    last_action_progress_t = t
                    continue
                st = _get_op_stats(name)
                if not st:
                    act_idx += 1
                    continue
                if t < redeploy_ready_t.get(name, 0.0):
                    if t - last_action_progress_t > 60.0 and not skill_daemon:
                        stalled_action = f"Deploy {name} [{loc[0]},{loc[1]}] (再部署CD中至 {redeploy_ready_t[name]:.1f}s)"
                        warnings.append(
                            SimEventLog(round(t, 1), "FATAL", "STALL", f"再部署CD卡轴: {stalled_action}")
                        )
                        act_idx = len(actions)
                    break
                if any(o.alive and o.name == name for o in active_ops):
                    warnings.append(
                        SimEventLog(
                            round(t, 1),
                            "WARN",
                            "ALREADY_DEPLOYED",
                            f"{name} 已在场，跳过重复部署 [{loc[0]},{loc[1]}]",
                        )
                    )
                    act_idx += 1
                    continue
                tx, ty = int(loc[0]), int(loc[1])
                if any(o.alive and (o.x, o.y) == (tx, ty) for o in active_ops):
                    if t - last_action_progress_t > 60.0 and not skill_daemon:
                        stalled_action = f"Deploy {name} [{tx},{ty}] (格子被占用)"
                        warnings.append(
                            SimEventLog(round(t, 1), "FATAL", "STALL", f"格子占用卡轴: {stalled_action}")
                        )
                        act_idx = len(actions)
                    break
                cnt = deploy_counts.get(name, 0)
                eff_cost = round(st.cost * (1.0 if cnt == 0 else (1.5 if cnt == 1 else 2.0)))
                if dp < eff_cost:
                    break
                live_count = sum(1 for o in active_ops if o.alive)
                if live_count >= stage.character_limit:
                    warnings.append(
                        SimEventLog(round(t, 1), "WARN", "LIMIT", f"部署 {name} 超过上限 {stage.character_limit}")
                    )
                    act_idx += 1
                    continue
                if req_kills > 0 and kills - req_kills >= 3:
                    warnings.append(
                        SimEventLog(
                            round(t, 1),
                            "WARN",
                            "KILLS_DRIFT",
                            f"Deploy {name} 预期 {req_kills} 杀触发，实际漂移至 {kills} 杀（被前置动作/费用/CD阻塞）",
                        )
                    )
                dp -= eff_cost
                deploy_counts[name] = cnt + 1
                deploy_counter += 1
                rot = rotate_range(st.range_offsets, direction)
                rtiles = {(tx + dx, ty + dy) for dx, dy in rot}
                op = ActiveOperator(
                    name=name,
                    stats=st,
                    x=tx,
                    y=ty,
                    direction=direction,
                    deploy_order=deploy_counter,
                    range_tiles=rtiles,
                    hp=st.max_hp,
                    sp=st.skill_init_sp,
                    skill_usage=op_usage.get(name, 1),
                )
                active_ops.append(op)
                timeline.append(
                    SimEventLog(
                        round(t, 1),
                        "INFO",
                        "DEPLOY",
                        f"部署 {name} [{op.x},{op.y}] {direction} (耗费 {eff_cost}, 余费 {int(dp)})",
                    )
                )
                act_idx += 1
                last_action_progress_t = t
                act_wait_until = t + (float(act.get("post_delay", 0)) / 1000.0) * speed_mult
                continue
            act_idx += 1

        # 4) Gather active Jammer zones & Frost drone aura positions
        active_jammers = [j for j in active_jammers if j[2] > t]

        def _is_jammed(ex: float, ey: float) -> bool:
            for jx, jy, _ in active_jammers:
                if math.hypot(ex - jx, ey - jy) <= 3.0:
                    return True
            return False

        frost_centers = [
            (en.x, en.y, en.event.enemy.frost_aura_radius, en.event.enemy.frost_aspd_debuff)
            for en in active_enemies
            if en.alive and en.event.enemy.is_frost_drone and not _is_jammed(en.x, en.y)
        ]

        def _aspd_mult(op: ActiveOperator) -> float:
            aspd_pts = 100.0
            if (op.permanent_active or op.skill_active_left > 0) and op.stats.skill_aspd_bonus:
                aspd_pts += op.stats.skill_aspd_bonus
            if op.name == "羽毛笔" and op.kill_stacks > 0:
                aspd_pts += op.kill_stacks * 3.0
            for fx, fy, frad, fdeb in frost_centers:
                if math.hypot(op.x - fx, op.y - fy) <= frad:
                    aspd_pts *= (1.0 - fdeb)
                    frost_affected_set.add(op.name)
                    break
            return max(0.2, aspd_pts / 100.0)

        # 5) Enemy regen, Mephisto aura, Faust stealth/ballistas, movement, blocking & leaks
        mephisto_alive = any(e.alive and e.event.enemy.is_mephisto for e in active_enemies)
        faust_alive = any(e.alive and e.event.enemy.is_faust for e in active_enemies)
        for en in active_enemies:
            if not en.alive:
                continue
            if en.event.enemy.hp_recovery_per_sec != 0:
                en.hp = min(en.max_hp, en.hp + en.event.enemy.hp_recovery_per_sec * dt)
                if en.hp <= 0:
                    en.alive = False
                    kills += 1
                    if en.blocked_by:
                        for ally in active_ops:
                            if ally.name == en.blocked_by and en.eid in ally.blocked_ids:
                                ally.blocked_ids.remove(en.eid)
                        en.blocked_by = None
                    continue
            if mephisto_alive and not en.event.enemy.is_mephisto:
                en.hp = min(en.max_hp, en.hp + 150.0 * dt)
            if en.invincible_left > 0:
                en.invincible_left = max(0.0, en.invincible_left - dt)

        # Activate Faust ballistas every 30s starting 15s after Faust spawns
        if faust_alive and faust_spawn_t is not None and faust_ballis_phases:
            while ballista_phase_idx < len(faust_ballis_phases) and t >= faust_spawn_t + 15.0 + ballista_phase_idx * 30.0:
                phase = faust_ballis_phases[ballista_phase_idx]
                for pact in (phase.get("actions") or []):
                    bkey = str(pact.get("key", ""))
                    if bkey in ballista_defs:
                        bd = ballista_defs[bkey]
                        active_ballistas.append(
                            {"x": bd["x"], "y": bd["y"], "dir": bd["dir"], "cd": 4.0}
                        )
                ballista_phase_idx += 1

        # Update operator stun & Myrtle non-blocking skill state
        live_ops = [o for o in active_ops if o.alive]
        for op in live_ops:
            if op.stun_left > 0:
                op.stun_left = max(0.0, op.stun_left - dt)
            if op.stun_left > 0 or (op.name == "桃金娘" and op.skill_active_left > 0):
                if op.blocked_ids:
                    for en in active_enemies:
                        if en.blocked_by == op.name:
                            en.blocked_by = None
                    op.blocked_ids.clear()

        for en in active_enemies:
            if not en.alive:
                continue
            if en.stun_left > 0:
                en.stun_left = max(0.0, en.stun_left - dt)
                continue
            if en.blocked_by:
                blocker = next((o for o in live_ops if o.name == en.blocked_by), None)
                if not blocker or blocker.stun_left > 0 or (blocker.name == "桃金娘" and blocker.skill_active_left > 0):
                    en.blocked_by = None
                else:
                    continue
            # Move forward along route (drones inside active jammer zone are stunned)
            if en.event.enemy.is_fly and _is_jammed(en.x, en.y):
                continue
            # Ground ranged enemies stop walking while any live operator is inside their attack range
            if (
                en.event.enemy.is_ranged
                and not en.event.enemy.is_fly
                and not en.event.enemy.is_faust
                and en.event.enemy.apply_way != "NONE"
                and any(
                    o.alive and math.hypot(o.x - en.x, o.y - en.y) <= en.event.enemy.range_radius
                    for o in live_ops
                )
            ):
                continue
            en.travel_t += dt
            en.x, en.y = _advance_pos_along_waypoints(en.event.waypoints, en.travel_t)
            # Check blocking for ground enemies
            if not en.event.enemy.is_fly:
                for op in live_ops:
                    if op.stats.position != "MELEE":
                        continue
                    if op.stun_left > 0 or (op.name == "桃金娘" and op.skill_active_left > 0):
                        continue
                    if math.hypot(en.x - op.x, en.y - op.y) <= 0.55:
                        if len(op.blocked_ids) < op.stats.block_cnt:
                            op.blocked_ids.append(en.eid)
                            en.blocked_by = op.name
                            break
                        else:
                            ck = (op.x, op.y)
                            if ck not in overflow_warned:
                                overflow_warned.add(ck)
                                max_block_overflow = max(max_block_overflow, len(op.blocked_ids) + 1 - op.stats.block_cnt)
                                warnings.append(
                                    SimEventLog(
                                        round(t, 1),
                                        "WARN",
                                        "BLOCK_OVERFLOW",
                                        f"{op.name} [{op.x},{op.y}] 阻挡数 {op.stats.block_cnt} 溢出，{en.event.enemy.name} 穿透防线",
                                    )
                                )
            # Check blue box leak
            if en.travel_t >= en.event.total_travel_time:
                en.alive = False
                en.leaked = True
                if first_leak_t is None:
                    first_leak_t = round(t, 1)
                life_point -= en.event.enemy.life_point_reduce
                leaks.append(
                    SimEventLog(
                        round(t, 1),
                        "FATAL",
                        "LEAK",
                        f"{en.event.enemy.name} (route#{en.event.route_index}) 突入蓝门 -{en.event.enemy.life_point_reduce} (剩余血量 {life_point})",
                    )
                )

        # 6) Operator SP, auto-skills, Vanguard DP, attacks & healing
        for op in live_ops:
            aspd = _aspd_mult(op)
            if not op.permanent_active:
                if op.skill_active_left > 0:
                    op.skill_active_left = max(0.0, op.skill_active_left - dt)
                else:
                    # Offensive-recovery instant hit-count skills (e.g., La Pluma S1) gain SP on attack instead of time
                    if not (op.stats.skill_hit_count > 1 and op.stats.skill_duration <= 1.0):
                        op.sp = min(op.stats.skill_sp_cost, op.sp + dt)
                    if (op.skill_usage > 0 or op.stats.auto_trigger) and op.sp >= op.stats.skill_sp_cost:
                        # Instant hit-count skills (e.g., La Pluma S1) stay charged until an attack lands
                        if op.stats.skill_hit_count > 1 and op.stats.skill_duration <= 1.0:
                            pass
                        else:
                            op.sp = 0.0
                            op.skill_active_left = max(0.5, op.stats.skill_duration)
                            if op.stats.permanent_after_uses > 0:
                                op.skill_uses_count += 1
                                if op.skill_uses_count >= op.stats.permanent_after_uses:
                                    op.permanent_active = True
                                    if op.stats.extra_range_offsets:
                                        extra_rot = rotate_range(op.stats.extra_range_offsets, op.direction)
                                        op.range_tiles |= {(op.x + dx, op.y + dy) for dx, dy in extra_rot}
                                    timeline.append(SimEventLog(round(t, 1), "INFO", "SKILL_PERM", f"{op.name} 进入永续技能态"))
                            if op.stats.is_vanguard_dp and op.stats.skill_dp_gain > 0:
                                dp = min(float(stage.max_cost), dp + op.stats.skill_dp_gain)
                            # Texas S2 Sword Rain burst: 2 hits Arts dmg + 3s stun in 2.5-tile radius
                            if op.name == "德克萨斯":
                                burst_dmg = 2.0 * op.stats.atk * op.stats.skill_atk_mult * dps_scale
                                for en in active_enemies:
                                    if en.alive and math.hypot(en.x - op.x, en.y - op.y) <= 2.5:
                                        en.hp -= _arts_dmg(burst_dmg, en.res)
                                        en.stun_left = max(en.stun_left, 3.0)
                                        if en.hp <= 0 and en.alive:
                                            en.alive = False
                                            kills += 1
                                            if en.blocked_by:
                                                for ally in live_ops:
                                                    if ally.name == en.blocked_by and en.eid in ally.blocked_ids:
                                                        ally.blocked_ids.remove(en.eid)
                                                en.blocked_by = None
                            # Texas the Omertosa S3 (剑雨): immediate 2-hit 165% Arts AoE + 2.0s stun in radius-2 diamond
                            if op.name == "缄默德克萨斯":
                                burst_dmg = 2.0 * op.stats.atk * op.stats.skill_atk_mult * dps_scale
                                for en in active_enemies:
                                    if en.alive and abs(en.x - op.x) + abs(en.y - op.y) <= 2.35:
                                        en.hp -= _arts_dmg(burst_dmg, en.res)
                                        en.stun_left = max(en.stun_left, 2.0)
                                        if en.hp <= 0 and en.alive:
                                            en.alive = False
                                            kills += 1
                                            if en.blocked_by:
                                                for ally in live_ops:
                                                    if ally.name == en.blocked_by and en.eid in ally.blocked_ids:
                                                        ally.blocked_ids.remove(en.eid)
                                                en.blocked_by = None
            # Texas the Omertosa S3 periodic sword rain: 1x/sec up to 4 targets, 165% Arts + 0.2s stun
            if op.name == "缄默德克萨斯" and op.skill_active_left > 0:
                if int((op.skill_active_left + dt) / 1.0) != int(op.skill_active_left / 1.0):
                    rain_targets = [
                        en
                        for en in active_enemies
                        if en.alive and abs(en.x - op.x) + abs(en.y - op.y) <= 2.35
                    ][:4]
                    rain_dmg = op.stats.atk * op.stats.skill_atk_mult * dps_scale
                    for en in rain_targets:
                        en.hp -= _arts_dmg(rain_dmg, en.res)
                        en.stun_left = max(en.stun_left, 0.2)
                        if en.hp <= 0 and en.alive:
                            en.alive = False
                            kills += 1
                            if en.blocked_by:
                                for ally in live_ops:
                                    if ally.name == en.blocked_by and en.eid in ally.blocked_ids:
                                        ally.blocked_ids.remove(en.eid)
                                en.blocked_by = None
            if op.stats.is_vanguard_dp:
                op.dp_timer += dt
                if op.dp_timer >= 22.0 and op.skill_usage == 0:
                    op.dp_timer = 0.0
                    dp = min(float(stage.max_cost), dp + 10.0)

            if op.stun_left > 0:
                continue

            op.atk_cd = max(0.0, op.atk_cd - dt * aspd)
            if op.atk_cd > 0:
                continue

            if op.stats.is_medic:
                cands = [
                    ally
                    for ally in live_ops
                    if not ally.stats.is_unhealable
                    and ally.hp < ally.stats.max_hp
                    and (ally.x, ally.y) in op.range_tiles
                ]
                if cands:
                    cands.sort(key=lambda a: a.hp / a.stats.max_hp)
                    skill_on = op.permanent_active or op.skill_active_left > 0
                    n_targets = op.stats.heal_targets if skill_on else 1
                    heal = op.stats.atk * (op.stats.skill_atk_mult if skill_on else 1.0)
                    for target in cands[:n_targets]:
                        eff_heal = heal
                        if op.stats.sub_profession == "healer":
                            if op.direction == "Right":
                                fwd, lat = target.x - op.x, abs(target.y - op.y)
                            elif op.direction == "Left":
                                fwd, lat = op.x - target.x, abs(target.y - op.y)
                            elif op.direction == "Up":
                                fwd, lat = op.y - target.y, abs(target.x - op.x)
                            else:
                                fwd, lat = target.y - op.y, abs(target.x - op.x)
                            if fwd > 2 or lat > 1:
                                eff_heal *= 0.80
                        target.hp = min(target.stats.max_hp, target.hp + eff_heal)
                    op.atk_cd = op.stats.base_attack_time
                continue

            # Target selection using continuous tile-range check
            in_range: list[ActiveEnemy] = []
            for en in active_enemies:
                if not en.alive or en.invincible_left > 0:
                    continue
                if en.event.enemy.is_fly and not op.stats.can_hit_air:
                    continue
                if _enemy_in_range(en, op):
                    in_range.append(en)
            if not in_range:
                continue

            if op.stats.is_aoe_ground:
                targets = [e for e in in_range if not e.event.enemy.is_fly]
                if not targets:
                    targets = in_range[:1]
            else:
                in_range.sort(
                    key=lambda e: (
                        0 if (op.stats.can_hit_air and e.event.enemy.is_fly) else 1,
                        0 if e.blocked_by == op.name else 1,
                        e.event.total_travel_time - e.travel_t,
                    )
                )
                targets = in_range[:1]

            did_hit = False
            charged_strike = (
                op.stats.skill_hit_count > 1
                and op.stats.skill_duration <= 1.0
                and op.sp >= op.stats.skill_sp_cost
            )
            skill_on = op.permanent_active or op.skill_active_left > 0 or charged_strike
            hit_count = op.stats.skill_hit_count if skill_on else 1
            if charged_strike:
                op.sp = 0.0
            for _ in range(hit_count):
                for en in targets:
                    if not en.alive:
                        continue
                    dmg = _calc_op_attack_damage(op, en, dps_scale)
                    en.hp -= dmg
                    did_hit = True
                    if op.stats.self_heal_per_hit > 0:
                        op.hp = min(op.stats.max_hp, op.hp + op.stats.self_heal_per_hit)
                    if en.hp <= 0 and en.alive:
                        en.alive = False
                        kills += 1
                        if op.name == "羽毛笔":
                            op.kill_stacks = min(12, op.kill_stacks + 1)
                        if en.blocked_by:
                            for ally in live_ops:
                                if ally.name == en.blocked_by and en.eid in ally.blocked_ids:
                                    ally.blocked_ids.remove(en.eid)
                            en.blocked_by = None
                        # Death boom hook (e.g., Infused Originium Slug)
                        if en.event.enemy.is_death_boom:
                            boom_atk = en.atk * en.event.enemy.death_boom_atk_mult
                            for ally in live_ops:
                                if math.hypot(ally.x - en.x, ally.y - en.y) <= en.event.enemy.death_boom_radius:
                                    ally.hp -= _arts_dmg(boom_atk, ally.stats.res)
            if did_hit:
                if op.stats.skill_hit_count > 1 and op.stats.skill_duration <= 1.0 and not charged_strike:
                    op.sp = min(op.stats.skill_sp_cost, op.sp + 1.0)
                op.atk_cd = op.stats.base_attack_time

        # 7) Enemy attacks (blocked melee + ranged targeting LAST deployed operator + Faust + ballistas)
        for bal in active_ballistas:
            bal["cd"] -= dt
            if bal["cd"] > 0:
                continue
            bal["cd"] = 4.0
            bx, by, bdir = bal["x"], bal["y"], bal["dir"]
            hit_cands: list[tuple[int, ActiveOperator]] = []
            for o in live_ops:
                if not o.alive:
                    continue
                if bdir == "LEFT" and o.y == by and o.x < bx:
                    hit_cands.append((bx - o.x, o))
                elif bdir == "RIGHT" and o.y == by and o.x > bx:
                    hit_cands.append((o.x - bx, o))
                elif bdir == "UP" and o.x == bx and o.y < by:
                    hit_cands.append((by - o.y, o))
                elif bdir == "DOWN" and o.x == bx and o.y > by:
                    hit_cands.append((o.y - by, o))
            if hit_cands:
                hit_cands.sort(key=lambda item: item[0])
                hit_op = hit_cands[0][1]
                hit_op.hp -= _phys_dmg(300.0 * atk_mult, hit_op.stats.defense)

        for en in active_enemies:
            if not en.alive or en.event.enemy.is_frost_drone or en.event.enemy.is_mephisto or en.event.enemy.apply_way == "NONE":
                continue
            if en.stun_left > 0:
                continue
            if en.event.enemy.is_fly and _is_jammed(en.x, en.y):
                continue
            if en.event.enemy.is_faust:
                en.crit_cd = max(0.0, en.crit_cd - dt)
            en.atk_cd = max(0.0, en.atk_cd - dt)
            if en.atk_cd > 0:
                continue
            target_op: ActiveOperator | None = None
            if en.event.enemy.is_faust:
                cands_f = [o for o in live_ops if o.alive]
                if cands_f:
                    cands_f.sort(key=lambda o: o.deploy_order, reverse=True)
                    target_op = cands_f[0]
            elif en.blocked_by:
                target_op = next((o for o in live_ops if o.name == en.blocked_by and o.alive), None)
            elif en.event.enemy.is_ranged:
                rad = en.event.enemy.range_radius if en.event.enemy.range_radius > 0.5 else 1.8
                in_r = [o for o in live_ops if o.alive and math.hypot(o.x - en.x, o.y - en.y) <= rad]
                if in_r:
                    in_r.sort(key=lambda o: o.deploy_order, reverse=True)
                    target_op = in_r[0]
            if target_op:
                atk_val = en.atk
                if en.event.enemy.is_faust and en.crit_cd <= 0:
                    atk_val = en.atk * en.event.enemy.faust_crit_mult
                    en.crit_cd = en.event.enemy.faust_crit_interval
                if en.event.enemy.is_arts_attack:
                    dmg = _arts_dmg(atk_val, target_op.stats.res)
                else:
                    dmg = _phys_dmg(atk_val, target_op.stats.defense)
                target_op.hp -= dmg
                if en.event.enemy.is_hammer:
                    en.hit_counter += 1
                    if en.hit_counter % 3 == 0:
                        target_op.stun_left = 5.0
                        for e2 in active_enemies:
                            if e2.blocked_by == target_op.name:
                                e2.blocked_by = None
                        target_op.blocked_ids.clear()
                en.atk_cd = en.event.enemy.base_attack_time

        # 8) Check operator deaths & min HP ratio
        for op in live_ops:
            if not op.alive:
                continue
            ratio = max(0.0, op.hp / op.stats.max_hp)
            min_op_hp_ratio = min(min_op_hp_ratio, ratio)
            if op.hp <= 0:
                op.alive = False
                redeploy_ready_t[op.name] = t + op.stats.respawn_time
                if first_death_t is None:
                    first_death_t = round(t, 1)
                if op.stats.position == "RANGED":
                    ranged_deaths += 1
                for en in active_enemies:
                    if en.blocked_by == op.name:
                        en.blocked_by = None
                op.blocked_ids.clear()
                deaths.append(
                    SimEventLog(
                        round(t, 1),
                        "FATAL",
                        "OP_DEATH",
                        f"{op.name} [{op.x},{op.y}] 阵亡 (deploy_order={op.deploy_order}, kills={kills}/{total_enemies})",
                    )
                )

        # 9) End conditions
        if life_point <= 0:
            break
        if next_spawn_idx >= total_enemies and all(not e.alive for e in active_enemies):
            break
        t += dt

    passed = life_point == stage.max_life_point and kills == total_enemies and stalled_action is None
    return SimResult(
        mode=mode,
        passed=passed,
        life_point=max(0, life_point),
        max_life_point=stage.max_life_point,
        kills=kills,
        total_enemies=total_enemies,
        duration=round(t, 1),
        min_op_hp_ratio=round(min_op_hp_ratio, 3),
        max_block_overflow=max_block_overflow,
        leaks=leaks,
        deaths=deaths,
        warnings=warnings,
        timeline=timeline,
        stalled_action=stalled_action,
        first_leak_t=first_leak_t,
        first_death_t=first_death_t,
        ranged_deaths=ranged_deaths,
        frost_affected_ops=sorted(frost_affected_set),
    )
