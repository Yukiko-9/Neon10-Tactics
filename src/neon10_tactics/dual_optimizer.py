from __future__ import annotations

import copy
import json
import random
from dataclasses import dataclass
from typing import Any

from .data_loader import GameDataRepository, StageData
from .external_verifier import ExternalSimOutcome, ExternalVerifier, RobustnessReport
from .path_timeline import flatten_spawn_events
from .risk_analyzer import run_static_checks
from .tactics_optimizer import DIRECTIONS, optimize_stage

FAST_REDEPLOY_NAMES = {"缄默德克萨斯", "砾", "德克萨斯"}


@dataclass
class DualCandidate:
    rank_label: str
    copilot: dict[str, Any]
    baseline: ExternalSimOutcome
    robust: RobustnessReport | None = None
    static_errors: int = 0
    static_warns: int = 0

    @property
    def robustness_passed(self) -> int:
        return self.robust.passed_count if self.robust else (1 if self.baseline.passed else 0)

    @property
    def robustness_total(self) -> int:
        return self.robust.total_count if self.robust else 1


def _action_signature(copilot: dict[str, Any]) -> str:
    return json.dumps(copilot.get("actions", []), ensure_ascii=False, sort_keys=True)


def _baseline_score(c: ExternalSimOutcome) -> tuple[Any, ...]:
    win_full = 1 if (c.result == "WIN" and c.life_cur == c.life_max and c.life_max > 0) else 0
    win_any = 1 if c.result == "WIN" else 0
    return (win_full, win_any, c.life_cur, c.kills, -len(c.deaths), -c.time_sec)


def _robust_score(cand: DualCandidate) -> tuple[Any, ...]:
    r = cand.robust
    passed = r.passed_count if r else 0
    deaths = r.total_deaths if r else len(cand.baseline.deaths)
    n_actions = len(cand.copilot.get("actions", []))
    return (
        1 if cand.static_errors == 0 else 0,
        passed,
        -deaths,
        -n_actions,
        -cand.baseline.time_sec,
    )


def _ensure_maa_envelope(copilot: dict[str, Any], stage_name: str, title: str = "") -> dict[str, Any]:
    out = copy.deepcopy(copilot)
    out["minimum_required"] = "v6.0.0"
    out["stage_name"] = stage_name
    if title:
        out.setdefault("doc", {})["title"] = title
    clean_opers = []
    seen = set()
    for op in out.get("opers", []):
        name = str(op.get("name", ""))
        if not name or name in seen:
            continue
        seen.add(name)
        clean_opers.append({"name": name, "skill_usage": int(op.get("skill_usage", 1))})
    out["opers"] = clean_opers
    actions = [a for a in out.get("actions", []) if a.get("type") != "SkillDaemon"]
    actions.append({"type": "SkillDaemon"})
    out["actions"] = actions
    return out


def _legal_tiles_for_pos(stage: StageData, pos: str) -> list[tuple[int, int]]:
    tiles = []
    for (x, y), t in stage.tiles.items():
        if t.buildable_type == "ALL":
            tiles.append((x, y))
        elif pos == "MELEE" and t.buildable_type == "MELEE":
            tiles.append((x, y))
        elif pos == "RANGED" and t.buildable_type == "RANGED":
            tiles.append((x, y))
    return sorted(tiles)


def _sanitize_and_validate(
    copilot: dict[str, Any],
    stage: StageData,
    box: dict[str, dict[str, Any]],
    repo: GameDataRepository,
) -> tuple[bool, int, int]:
    """Quick structural & static safety gate before running 30fps sim."""
    op_names = {o["name"] for o in copilot.get("opers", [])}
    alive: dict[str, tuple[int, int]] = {}
    occupied: set[tuple[int, int]] = set()
    for act in copilot.get("actions", []):
        atype = act.get("type")
        if atype == "Deploy":
            name = act.get("name", "")
            loc = act.get("location")
            if name not in op_names or not isinstance(loc, list) or len(loc) != 2:
                return False, 1, 0
            x, y = int(loc[0]), int(loc[1])
            tile = stage.get_tile(x, y)
            if not tile:
                return False, 1, 0
            stats = repo.get_operator_stats(name, box.get(name, {}))
            if tile.buildable_type != "ALL" and tile.buildable_type != stats.position:
                return False, 1, 0
            # If redeploying an operator (after death/previous retreat), free its prior slot first
            if name in alive:
                occupied.discard(alive.pop(name))
            is_late_redeploy = int(act.get("kills", 0) or 0) > 0
            if (x, y) in occupied:
                if is_late_redeploy:
                    # Late kills-gated backup deploy may reuse a fallen operator's tile
                    for prev_n, prev_pos in list(alive.items()):
                        if prev_pos == (x, y):
                            occupied.discard(alive.pop(prev_n))
                else:
                    return False, 1, 0
            if len(alive) >= stage.character_limit:
                if is_late_redeploy:
                    # At most 1 slot may be freed by a fallen op at late wave
                    pass
                else:
                    return False, 1, 0
            alive[name] = (x, y)
            occupied.add((x, y))
        elif atype == "Retreat":
            name = act.get("name", "")
            if name in alive:
                occupied.discard(alive.pop(name))

    findings = run_static_checks(stage, copilot, box, repo)
    errs = sum(1 for f in findings if f.severity == "ERROR")
    warns = sum(1 for f in findings if f.severity == "WARN")
    return errs == 0, errs, warns


def _split_core_and_tail(actions: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split actions into opening core (kills == 0) and kills-gated wave/tail actions."""
    no_daemon = [copy.deepcopy(a) for a in actions if a.get("type") != "SkillDaemon"]
    split_idx = len(no_daemon)
    for i, a in enumerate(no_daemon):
        if int(a.get("kills", 0) or 0) > 0:
            split_idx = i
            break
    return no_daemon[:split_idx], no_daemon[split_idx:]


def _sort_tail_blocks(tail: list[dict[str, Any]], max_kills: int) -> list[dict[str, Any]]:
    """Group consecutive [Deploy, Retreat] pairs, clamp ALL kills <= max_kills, and sort ascending."""
    blocks: list[tuple[int, list[dict[str, Any]]]] = []
    i = 0
    while i < len(tail):
        act = copy.deepcopy(tail[i])
        if "kills" in act:
            act["kills"] = max(1, min(max_kills, int(act["kills"] or 1)))
            k_val = int(act["kills"])
        else:
            k_val = 0
        if (
            act.get("type") == "Deploy"
            and i + 1 < len(tail)
            and tail[i + 1].get("type") == "Retreat"
            and tail[i + 1].get("name") == act.get("name")
        ):
            nxt = copy.deepcopy(tail[i + 1])
            if "kills" in nxt:
                nxt["kills"] = max(1, min(max_kills, int(nxt["kills"] or 1)))
            blocks.append((k_val, [act, nxt]))
            i += 2
        else:
            blocks.append((k_val, [act]))
            i += 1
    blocks.sort(key=lambda item: item[0])
    out: list[dict[str, Any]] = []
    for _k, grp in blocks:
        out.extend(grp)
    return out


def _mutate_copilot(
    parent: dict[str, Any],
    stage: StageData,
    box: dict[str, dict[str, Any]],
    repo: GameDataRepository,
    rng: random.Random,
    *,
    last_deaths: list[dict[str, Any]] | None = None,
    fixed_squad: bool = False,
    max_kills: int = 40,
    tail_focus: bool = False,
) -> dict[str, Any]:
    """Apply 1–2 tactical mutations preserving legal MAA v6.0.0 structure."""
    cop = copy.deepcopy(parent)
    core, tail = _split_core_and_tail(cop.get("actions", []))
    opers = cop.get("opers", [])
    op_names = [o["name"] for o in opers]

    melee_tiles = _legal_tiles_for_pos(stage, "MELEE")
    ranged_tiles = _legal_tiles_for_pos(stage, "RANGED")

    def op_pos(name: str) -> str:
        return repo.get_operator_stats(name, box.get(name, {})).position

    def valid_tiles(name: str) -> list[tuple[int, int]]:
        return melee_tiles if op_pos(name) == "MELEE" else ranged_tiles

    core_deploys = [i for i, a in enumerate(core) if a.get("type") == "Deploy"]
    fast_ops = [n for n in op_names if n in ("缄默德克萨斯", "砾")]
    n_muts = rng.choice([1, 1, 2])

    for _ in range(n_muts):
        weights = (
            [6, 0, 0, 8, 0, 30, 22, 24, 10, 0]
            if tail_focus
            else [18, 22, 16, 15, 12, 18, 12, 10, 6, 5]
        )
        op_choice = rng.choices(
            [
                "rotate", "shift_tile", "swap_order", "swap_bench",
                "insert_extra", "tune_drop", "add_drop", "backup_redeploy",
                "prune_tail", "toggle_skill_usage",
            ],
            weights=weights,
            k=1,
        )[0]

        if op_choice == "rotate" and core_deploys:
            idx = rng.choice(core_deploys)
            cur = core[idx].get("direction", "Right")
            choices = [d for d in DIRECTIONS if d != cur]
            core[idx]["direction"] = rng.choice(choices)

        elif op_choice == "shift_tile" and core_deploys:
            idx = rng.choice(core_deploys)
            name = core[idx]["name"]
            old_loc = list(core[idx]["location"])
            candidates = valid_tiles(name)
            occupied = {tuple(core[j]["location"]) for j in core_deploys if j != idx}
            # Prefer nearby tiles (Manhattan <= 3) half the time
            free = [t for t in candidates if t not in occupied]
            if free:
                nearby = [t for t in free if abs(t[0] - old_loc[0]) + abs(t[1] - old_loc[1]) <= 3]
                new_loc = list(rng.choice(nearby if (nearby and rng.random() < 0.7) else free))
                core[idx]["location"] = new_loc
                for a in core + tail:
                    if a.get("type") == "Retreat" and a.get("name") == name and a.get("location") == old_loc:
                        a["location"] = list(new_loc)

        elif op_choice == "swap_order" and len(core_deploys) >= 2:
            i1, i2 = rng.sample(core_deploys, 2)
            core[i1], core[i2] = core[i2], core[i1]

        elif op_choice == "swap_bench" and core_deploys:
            deployed_names = {core[i]["name"] for i in core_deploys}
            bench = [n for n in op_names if n not in deployed_names and n not in ("桃金娘", "缄默德克萨斯", "砾")]
            if not bench and not fixed_squad:
                bench = [n for n in box.keys() if n not in deployed_names and n not in ("桃金娘", "缄默德克萨斯", "砾")]
            if bench:
                idx = rng.choice(core_deploys)
                old_name = core[idx]["name"]
                if old_name in ("桃金娘", "德克萨斯", "絮雨", "末药") and rng.random() < 0.65:
                    continue
                new_name = rng.choice(bench)
                if op_pos(new_name) == op_pos(old_name):
                    core[idx]["name"] = new_name
                    for a in core + tail:
                        if a.get("type") == "Retreat" and a.get("name") == old_name:
                            a["name"] = new_name
                    if new_name not in op_names:
                        opers.append({"name": new_name, "skill_usage": 1})
                        op_names.append(new_name)

        elif op_choice == "insert_extra":
            # Fill unused deploy slot (e.g. after retreating vanguard, deploy Radian/Platinum!)
            alive_names = set()
            occupied = set()
            for a in core:
                if a.get("type") == "Deploy":
                    alive_names.add(a["name"])
                    occupied.add(tuple(a["location"]))
                elif a.get("type") == "Retreat":
                    alive_names.discard(a["name"])
                    if a.get("location"):
                        occupied.discard(tuple(a["location"]))
            if len(alive_names) < stage.character_limit:
                bench = [n for n in op_names if n not in alive_names and n not in ("桃金娘", "缄默德克萨斯", "砾")]
                if bench:
                    new_name = rng.choice(bench)
                    free = [t for t in valid_tiles(new_name) if t not in occupied]
                    if free:
                        tx, ty = rng.choice(free)
                        ins_pos = len(core)
                        core.insert(
                            ins_pos,
                            {
                                "type": "Deploy",
                                "name": new_name,
                                "location": [tx, ty],
                                "direction": rng.choice(DIRECTIONS),
                            },
                        )

        elif op_choice == "tune_drop":
            drop_indices = [i for i, a in enumerate(tail) if a.get("type") == "Deploy" and a.get("name") in fast_ops]
            if drop_indices:
                idx = rng.choice(drop_indices)
                act = tail[idx]
                delta = rng.choice([-4, -3, -2, -1, 1, 2, 3, 4])
                if "kills" in act:
                    act["kills"] = max(1, min(max_kills, int(act["kills"]) + delta))
                if rng.random() < 0.45:
                    free_m = [list(t) for t in melee_tiles if tuple(t) not in {tuple(core[j]["location"]) for j in core_deploys}]
                    if free_m:
                        new_loc = rng.choice(free_m)
                        old_loc = list(act["location"])
                        act["location"] = new_loc
                        if idx + 1 < len(tail) and tail[idx + 1].get("type") == "Retreat" and tail[idx + 1].get("name") == act["name"]:
                            if tail[idx + 1].get("location") == old_loc:
                                tail[idx + 1]["location"] = list(new_loc)
                if rng.random() < 0.35:
                    act["direction"] = rng.choice(DIRECTIONS)

        elif op_choice == "add_drop" and fast_ops:
            drop_name = rng.choice(fast_ops)
            free_m = [list(t) for t in melee_tiles if tuple(t) not in {tuple(core[j]["location"]) for j in core_deploys}]
            if free_m:
                loc = rng.choice(free_m)
                k = rng.randint(6, max(6, max_kills - 2))
                tail.append(
                    {
                        "type": "Deploy",
                        "name": drop_name,
                        "location": loc,
                        "direction": rng.choice(DIRECTIONS),
                        "kills": k,
                        "post_delay": 4500,
                    }
                )
                tail.append({"type": "Retreat", "name": drop_name, "location": list(loc)})

        elif op_choice == "backup_redeploy" and last_deaths:
            # Re-deploy a fallen operator (or unused bench op of matching position) near the late wave cleanup threshold
            d = rng.choice(last_deaths)
            dname = d.get("op", "")
            pos = d.get("pos")
            if dname in op_names and isinstance(pos, list) and len(pos) == 2 and dname not in ("桃金娘", "缄默德克萨斯", "砾"):
                existing_k = [int(a.get("kills", 0) or 0) for a in tail if a.get("type") == "Deploy"]
                k = max(8, min(max_kills - 2, max(existing_k) if existing_k else max(12, max_kills - 6)))
                if rng.random() < 0.5:
                    k = max(8, min(max_kills - 1, rng.randint(max(12, max_kills - 10), max_kills - 1)))
                target_name = dname
                if rng.random() < 0.5:
                    want_pos = op_pos(dname)
                    deployed_now = {a.get("name") for a in core if a.get("type") == "Deploy"}
                    bench_match = [
                        n for n in op_names
                        if n not in deployed_now and n not in ("桃金娘", "缄默德克萨斯", "砾") and op_pos(n) == want_pos
                    ]
                    if bench_match:
                        target_name = rng.choice(bench_match)
                orig_dir = next(
                    (a.get("direction", "Right") for a in core if a.get("type") == "Deploy" and a.get("name") == dname),
                    rng.choice(DIRECTIONS),
                )
                already = any(a.get("type") == "Deploy" and a.get("name") == target_name and abs(int(a.get("kills", 0) or 0) - k) <= 3 for a in tail)
                if not already:
                    # If replacing another core operator on the same tile, insert an explicit Retreat first
                    occupant = next(
                        (a.get("name") for a in core if a.get("type") == "Deploy" and a.get("location") == list(pos) and a.get("name") != target_name),
                        None,
                    )
                    if occupant:
                        has_retreat = any(
                            a.get("type") == "Retreat" and a.get("name") == occupant and a.get("location") == list(pos)
                            for a in tail
                        )
                        if not has_retreat:
                            tail.append(
                                {
                                    "type": "Retreat",
                                    "name": occupant,
                                    "location": list(pos),
                                    "kills": k,
                                }
                            )
                    tail.append(
                        {
                            "type": "Deploy",
                            "name": target_name,
                            "location": list(pos),
                            "direction": orig_dir,
                            "kills": k,
                        }
                    )

        elif op_choice == "toggle_skill_usage" and opers:
            toggleable = [o for o in opers if o["name"] not in ("缄默德克萨斯", "砾", "桃金娘")]
            if toggleable:
                chosen = rng.choice(toggleable)
                chosen["skill_usage"] = 0 if int(chosen.get("skill_usage", 1)) == 1 else 1

        elif op_choice == "prune_tail" and len(tail) >= 2:
            drop_pairs = [
                i for i in range(len(tail) - 1)
                if tail[i].get("type") == "Deploy" and tail[i + 1].get("type") == "Retreat"
                and tail[i].get("name") == tail[i + 1].get("name")
            ]
            if drop_pairs:
                i = rng.choice(drop_pairs)
                del tail[i : i + 2]

    tail = _sort_tail_blocks(tail, max_kills=max_kills)
    cop["opers"] = opers
    cop["actions"] = [*core, *tail, {"type": "SkillDaemon"}]
    return _ensure_maa_envelope(cop, stage.stage_name)


def dual_optimize_stage(
    stage_name: str,
    box: dict[str, dict[str, Any]],
    repo: GameDataRepository,
    verifier: ExternalVerifier,
    *,
    num_candidates: int = 120,
    rounds: int = 5,
    seed: int = 42,
    seed_copilot: dict[str, Any] | None = None,
    fixed_squad: bool = False,
    strict: bool = False,
    workers: int | None = None,
) -> tuple[DualCandidate, list[DualCandidate], str]:
    """Three-stage Dual-Engine Evolutionary Optimizer maximizing 30fps hard robustness."""
    rng = random.Random(seed)
    stage = repo.load_stage(stage_name)
    total_enemies = max(10, len(flatten_spawn_events(stage, repo)))
    max_kills = max(1, total_enemies - 1)
    seen_sigs: set[str] = set()
    pool: list[DualCandidate] = []

    def try_add_seed(seeds: list[dict[str, Any]], cop: dict[str, Any]) -> None:
        env = _ensure_maa_envelope(cop, stage_name)
        ok, _errs, _warns = _sanitize_and_validate(env, stage, box, repo)
        if not ok:
            return
        sig = _action_signature(env)
        if sig not in seen_sigs:
            seen_sigs.add(sig)
            seeds.append(env)

    # Stage A: Diverse Seeding
    seeds: list[dict[str, Any]] = []
    if seed_copilot is not None:
        env_seed = _ensure_maa_envelope(seed_copilot, stage_name)
        s_ok, s_errs, s_warns = _sanitize_and_validate(env_seed, stage, box, repo)
        print(f"[DUAL SEED-CHECK] ok={s_ok} static_errors={s_errs} static_warns={s_warns}", flush=True)
        if s_ok:
            try_add_seed(seeds, seed_copilot)
        # Generate structural variants from seed (insert unused bench op into free slot, flip facings, etc.)
        for _ in range(36):
            mut = _mutate_copilot(seed_copilot, stage, box, repo, rng, fixed_squad=fixed_squad, max_kills=max_kills)
            try_add_seed(seeds, mut)

    print(f"[DUAL SEEDS] accepted={len(seeds)} (seed_provided={seed_copilot is not None})", flush=True)

    # Add coarse optimizer seeds if we need more diversity or no seed was given
    if seed_copilot is None or len(seeds) < 12:
        try:
            coarse_best, coarse_top5, _ = optimize_stage(
                stage_name, box, repo, num_candidates=max(40, num_candidates // 3), seed=seed
            )
            for c in [coarse_best, *coarse_top5]:
                try_add_seed(seeds, c.copilot)
        except Exception:
            pass

    if not seeds:
        raise RuntimeError(f"Failed to generate any legal initial copilot seeds for {stage_name}")

    per_round = max(12, num_candidates // max(1, rounds))

    with verifier.open_batch(stage_name, workers=workers) as session:
        n_workers = getattr(session, "workers", 1)
        print(f"[DUAL POOL] workers={n_workers}", flush=True)

        # Evaluate initial seeds in parallel on baseline 30fps
        valid_seeds: list[tuple[dict[str, Any], int, int]] = []
        for cop in seeds:
            ok, errs, warns = _sanitize_and_validate(cop, stage, box, repo)
            if ok:
                valid_seeds.append((cop, errs, warns))
        seed_results = session.eval_many([x[0] for x in valid_seeds], mode="single")
        for (cop, errs, warns), res in zip(valid_seeds, seed_results):
            pool.append(DualCandidate(rank_label="seed", copilot=cop, baseline=res, static_errors=errs, static_warns=warns))

        pool.sort(key=lambda c: _baseline_score(c.baseline), reverse=True)

        # Stage B: Baseline 30fps Evolutionary Search
        elite_k = 10
        for r_idx in range(rounds):
            parents = pool[:elite_k]
            children: list[tuple[dict[str, Any], int, int]] = []
            attempts = 0
            while len(children) < per_round and attempts < per_round * 6:
                attempts += 1
                parent = rng.choice(parents)
                child = _mutate_copilot(
                    parent.copilot,
                    stage,
                    box,
                    repo,
                    rng,
                    last_deaths=parent.baseline.deaths,
                    fixed_squad=fixed_squad,
                    max_kills=max_kills,
                )
                ok, errs, warns = _sanitize_and_validate(child, stage, box, repo)
                if not ok:
                    continue
                sig = _action_signature(child)
                if sig in seen_sigs:
                    continue
                seen_sigs.add(sig)
                children.append((child, errs, warns))

            child_results = session.eval_many([x[0] for x in children], mode="single")
            for (child, errs, warns), res in zip(children, child_results):
                pool.append(
                    DualCandidate(
                        rank_label=f"r{r_idx + 1}",
                        copilot=child,
                        baseline=res,
                        static_errors=errs,
                        static_warns=warns,
                    )
                )

            pool.sort(key=lambda c: _baseline_score(c.baseline), reverse=True)
            best_b = pool[0].baseline
            print(
                f"[DUAL R{r_idx + 1}/{rounds}] evals={len(pool)} best_baseline={best_b.result} "
                f"life={best_b.life_cur}/{best_b.life_max} kills={best_b.kills}/{best_b.total_enemies} "
                f"deaths={len(best_b.deaths)}",
                flush=True,
            )

        # Stage C: Hard 5-Profile (or 6-Profile strict) Robustness Evolution (parallel!)
        robust_pool: list[DualCandidate] = []
        top_for_robust = pool[: min(16, len(pool))]
        target_total = 6 if strict else 5
        rob_mode = "strict" if strict else "robust"
        rob_reports = session.eval_many([c.copilot for c in top_for_robust], mode=rob_mode)
        for cand, rep in zip(top_for_robust, rob_reports):
            cand.robust = rep
            robust_pool.append(cand)
        robust_pool.sort(key=_robust_score, reverse=True)

        print(
            f"[DUAL ROBUST-INIT] top={robust_pool[0].robustness_passed}/{robust_pool[0].robustness_total} "
            f"deaths={robust_pool[0].robust.total_deaths if robust_pool[0].robust else 0}",
            flush=True,
        )

        # Targeted robustness refinement if not yet perfect (or to drive deaths -> 0)
        refine_rounds = 4
        prev_best_score = _robust_score(robust_pool[0])
        for rr in range(refine_rounds):
            cur_best = robust_pool[0]
            if cur_best.robust and cur_best.robust.all_passed and cur_best.robust.total_deaths == 0:
                break
            r_parents = robust_pool[:6]
            batch_muts: list[tuple[dict[str, Any], int, int]] = []
            attempts = 0
            use_tail_focus = bool(cur_best.baseline.result == "WIN" and cur_best.baseline.life_cur == cur_best.baseline.life_max)
            target_muts = max(12, per_round // 2)
            while len(batch_muts) < target_muts and attempts < per_round * 5:
                attempts += 1
                p = rng.choice(r_parents)
                all_deaths = [d for prof in (p.robust.profiles if p.robust else []) for d in prof.deaths]
                child = _mutate_copilot(
                    p.copilot,
                    stage,
                    box,
                    repo,
                    rng,
                    last_deaths=all_deaths or p.baseline.deaths,
                    fixed_squad=fixed_squad,
                    max_kills=max_kills,
                    tail_focus=use_tail_focus,
                )
                ok, errs, warns = _sanitize_and_validate(child, stage, box, repo)
                if not ok:
                    continue
                sig = _action_signature(child)
                if sig in seen_sigs:
                    continue
                seen_sigs.add(sig)
                batch_muts.append((child, errs, warns))

            b_results = session.eval_many([x[0] for x in batch_muts], mode="single")
            qualifiers: list[tuple[dict[str, Any], int, int, ExternalSimOutcome]] = []
            floor_score = _baseline_score(robust_pool[-1].baseline)
            for (child, errs, warns), b_res in zip(batch_muts, b_results):
                if b_res.result == "WIN" or _baseline_score(b_res) >= floor_score:
                    qualifiers.append((child, errs, warns, b_res))

            q_reports = session.eval_many([x[0] for x in qualifiers], mode=rob_mode)
            for (child, errs, warns, b_res), rep in zip(qualifiers, q_reports):
                robust_pool.append(
                    DualCandidate(
                        rank_label=f"rob{rr + 1}",
                        copilot=child,
                        baseline=b_res,
                        robust=rep,
                        static_errors=errs,
                        static_warns=warns,
                    )
                )
            robust_pool.sort(key=_robust_score, reverse=True)
            cb = robust_pool[0]
            cur_score = _robust_score(cb)
            print(
                f"[DUAL ROBUST-R{rr + 1}/{refine_rounds}] best={cb.robustness_passed}/{target_total} "
                f"deaths={cb.robust.total_deaths if cb.robust else 0} actions={len(cb.copilot.get('actions', []))}",
                flush=True,
            )
            if cur_score > prev_best_score and cb.robust:
                prev_best_score = cur_score
                prof_summary = " | ".join(
                    f"{p.profile}:{'PASS' if p.passed else 'FAIL'}({p.life_cur}/{p.life_max},d={len(p.deaths)})"
                    for p in cb.robust.profiles
                )
                print(f"   NEW BEST: {prof_summary}", flush=True)

    best = robust_pool[0]
    top5 = robust_pool[:5]
    best.copilot.setdefault("doc", {})["title"] = (
        f"{stage_name} Neon10-Tactics v0.5 ({best.robustness_passed}/{best.robustness_total} Robust)"
    )
    best.copilot.setdefault("doc", {})["details"] = (
        f"Dual-Engine 30fps verified: {best.robustness_passed}/{best.robustness_total} perturbation profiles PASS, "
        f"total deaths across profiles={best.robust.total_deaths if best.robust else 0}."
    )

    lines = [
        f"# Neon10-Tactics v0.5 双引擎鲁棒寻优报告 · `{stage_name}`",
        "",
        f"- **总评估候选数**：`{len(pool)}`（Baseline） / `{len(robust_pool)}`（Full Robust）",
        f"- **最优解硬核鲁棒性**：**`{best.robustness_passed}/{best.robustness_total}`**",
        f"- **静态硬检**：ERROR=`{best.static_errors}`, WARN=`{best.static_warns}`",
        f"- **动作总数**：`{len(best.copilot.get('actions', []))}`",
        "",
    ]
    if best.robust:
        lines.append(best.robust.to_markdown())
    lines.extend([
        "## Top 5 候选对比",
        "",
        "| 排名 | 来源 | 鲁棒性得分 | 跨扰动总阵亡 | Baseline 结果 | 动作数 |",
        "| --- | --- | --- | --- | --- | --- |",
    ])
    for i, c in enumerate(top5, 1):
        lines.append(
            f"| #{i} | `{c.rank_label}` | **{c.robustness_passed}/{c.robustness_total}** | "
            f"{c.robust.total_deaths if c.robust else len(c.baseline.deaths)} | "
            f"`{c.baseline.result}` ({c.baseline.life_cur}/{c.baseline.life_max}) | "
            f"{len(c.copilot.get('actions', []))} |"
        )
    lines.append("")
    return best, top5, "\n".join(lines)
