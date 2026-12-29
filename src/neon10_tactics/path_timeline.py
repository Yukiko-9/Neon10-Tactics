from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

from .data_loader import EnemyStats, GameDataRepository, StageData

DIR_4 = ((1, 0), (-1, 0), (0, 1), (0, -1))
# Verified Arknights physics constant: moveSpeed=1.0 equals 0.5 tiles/second (2.0s per tile).
MOVE_SPEED_TO_TILES_PER_SEC = 0.5


@dataclass
class SpawnEvent:
    spawn_time: float
    enemy_key: str
    route_index: int
    enemy: EnemyStats
    waypoints: list[tuple[float, float, float]]  # (t_offset_from_spawn, x, y)

    def position_at(self, now: float) -> tuple[float, float] | None:
        dt = now - self.spawn_time
        if dt < 0:
            return None
        pts = self.waypoints
        if not pts:
            return None
        if dt >= pts[-1][0]:
            return (pts[-1][1], pts[-1][2])
        for i in range(len(pts) - 1):
            t0, x0, y0 = pts[i]
            t1, x1, y1 = pts[i + 1]
            if t0 <= dt <= t1:
                if t1 <= t0:
                    return (x1, y1)
                r = (dt - t0) / (t1 - t0)
                return (x0 + (x1 - x0) * r, y0 + (y1 - y0) * r)
        return (pts[-1][1], pts[-1][2])

    @property
    def total_travel_time(self) -> float:
        return self.waypoints[-1][0] if self.waypoints else 0.0

    def first_arrival_to_tile(self, tx: int, ty: int, radius: float = 0.6) -> float | None:
        for t_off, x, y in self.waypoints:
            if math.hypot(x - tx, y - ty) <= radius:
                return self.spawn_time + t_off
        return None


def _spfa_ground_path(
    stage: StageData, start: tuple[int, int], goal: tuple[int, int]
) -> list[tuple[int, int]]:
    if start == goal:
        return [start]
    dist: dict[tuple[int, int], int] = {start: 0}
    prev: dict[tuple[int, int], tuple[int, int]] = {}
    q: deque[tuple[int, int]] = deque([start])
    in_q = {start}
    while q:
        cx, cy = q.popleft()
        in_q.discard((cx, cy))
        cur_d = dist[(cx, cy)]
        for dx, dy in DIR_4:
            nx, ny = cx + dx, cy + dy
            tile = stage.get_tile(nx, ny)
            if not tile:
                continue
            if tile.passable_mask != "ALL":
                continue
            if tile.tile_key in ("tile_wall", "tile_forbidden") and (nx, ny) != goal:
                continue
            step = 1
            nd = cur_d + step
            if nd < dist.get((nx, ny), 10**9):
                dist[(nx, ny)] = nd
                prev[(nx, ny)] = (cx, cy)
                if (nx, ny) not in in_q:
                    q.append((nx, ny))
                    in_q.add((nx, ny))
    if goal not in prev:
        return [start, goal]
    path = [goal]
    cur = goal
    while cur != start:
        cur = prev[cur]
        path.append(cur)
    path.reverse()
    return path


def _build_route_waypoints(
    stage: StageData, route: dict[str, Any], speed: float
) -> list[tuple[float, float, float]]:
    """Build (t_offset, x, y) waypoints in MAA coordinates (y = height - 1 - row)."""
    h = stage.height
    motion = str(route.get("motionMode", "WALK"))
    is_fly = motion in ("FLY", "1") or route.get("motionMode") == 1

    sp = route.get("startPosition", {"col": 0, "row": 0})
    ep = route.get("endPosition", {"col": 0, "row": 0})
    cur_pos = (int(sp["col"]), h - 1 - int(sp["row"]))
    goal_pos = (int(ep["col"]), h - 1 - int(ep["row"]))

    t_cur = 0.0
    wps: list[tuple[float, float, float]] = [(0.0, float(cur_pos[0]), float(cur_pos[1]))]

    def _move_to(target: tuple[int, int]) -> None:
        nonlocal cur_pos, t_cur
        if target == cur_pos:
            return
        if is_fly:
            d = math.hypot(target[0] - cur_pos[0], target[1] - cur_pos[1])
            t_cur += d / max(0.05, speed * MOVE_SPEED_TO_TILES_PER_SEC)
            cur_pos = target
            wps.append((round(t_cur, 2), float(cur_pos[0]), float(cur_pos[1])))
        else:
            seg = _spfa_ground_path(stage, cur_pos, target)
            for node in seg[1:]:
                d = math.hypot(node[0] - cur_pos[0], node[1] - cur_pos[1])
                t_cur += d / max(0.05, speed * MOVE_SPEED_TO_TILES_PER_SEC)
                cur_pos = node
                wps.append((round(t_cur, 2), float(cur_pos[0]), float(cur_pos[1])))

    for cp in route.get("checkpoints", []):
        ctype = str(cp.get("type", ""))
        if ctype in ("MOVE", "0"):
            pos = cp.get("position", {"col": cur_pos[0], "row": h - 1 - cur_pos[1]})
            _move_to((int(pos["col"]), h - 1 - int(pos["row"])))
        elif ctype in ("WAIT_FOR_SECONDS", "1", "WAIT_FOR_PLAY_TIME", "2"):
            wait_s = float(cp.get("time", 0.0))
            if wait_s > 0:
                t_cur += wait_s
                wps.append((round(t_cur, 2), float(cur_pos[0]), float(cur_pos[1])))
        elif ctype in ("WAIT_CURRENT_FRAGMENT_TIME", "3"):
            wait_s = float(cp.get("time", 0.0))
            if wait_s > 0:
                t_cur = max(t_cur, wait_s)
                wps.append((round(t_cur, 2), float(cur_pos[0]), float(cur_pos[1])))
        elif ctype == "DISAPPEAR":
            wps.append((round(t_cur, 2), float(cur_pos[0]), float(cur_pos[1])))
        elif ctype == "APPEAR_AT_POS":
            pos = cp.get("position", {"col": cur_pos[0], "row": h - 1 - cur_pos[1]})
            cur_pos = (int(pos["col"]), h - 1 - int(pos["row"]))
            wps.append((round(t_cur, 2), float(cur_pos[0]), float(cur_pos[1])))

    _move_to(goal_pos)
    return wps


def flatten_spawn_events(stage: StageData, repo: GameDataRepository) -> list[SpawnEvent]:
    """Flatten stage waves -> fragments -> actions into a sorted SpawnEvent list."""
    events: list[SpawnEvent] = []
    wp_cache: dict[tuple[int, str], list[tuple[float, float, float]]] = {}
    enemy_cache: dict[str, EnemyStats] = {}

    t_wave = 0.0
    for wave in stage.waves:
        t_wave += float(wave.get("preDelay", 0.0))
        t_cursor = t_wave
        for frag in wave.get("fragments", []):
            t_frag = t_cursor + float(frag.get("preDelay", 0.0))
            acts = frag.get("actions", [])
            frag_span = max(
                (
                    float(a.get("preDelay", 0.0))
                    + max(0, int(a.get("count", 1)) - 1) * float(a.get("interval", 0.0))
                    for a in acts
                ),
                default=0.0,
            )
            for act in acts:
                atype = act.get("actionType")
                if atype not in (0, "SPAWN"):
                    continue
                ekey = str(act.get("key", ""))
                count = int(act.get("count", 1))
                interval = float(act.get("interval", 0.0))
                pre = float(act.get("preDelay", 0.0))
                ridx = int(act.get("routeIndex", 0))
                if ekey not in enemy_cache:
                    enemy_cache[ekey] = repo.get_enemy_stats(ekey, stage)
                estats = enemy_cache[ekey]
                ck = (ridx, ekey)
                if ck not in wp_cache:
                    route = stage.routes[ridx] if ridx < len(stage.routes) else {}
                    wp_cache[ck] = _build_route_waypoints(stage, route, estats.move_speed)
                wps = wp_cache[ck]
                for i in range(count):
                    events.append(
                        SpawnEvent(
                            spawn_time=round(t_frag + pre + i * interval, 2),
                            enemy_key=ekey,
                            route_index=ridx,
                            enemy=estats,
                            waypoints=wps,
                        )
                    )
            t_cursor = t_frag + frag_span
        t_wave = t_cursor + float(wave.get("postDelay", 0.0))
    events.sort(key=lambda e: (e.spawn_time, e.enemy_key, e.route_index))
    return events


def get_frost_aura_zones(
    events: list[SpawnEvent], until_time: float = 120.0
) -> list[tuple[float, float, float, float]]:
    """Return (x, y, hover_start_t, hover_end_t) for Frost drones hovering early/mid game."""
    zones: list[tuple[float, float, float, float]] = []
    seen: set[tuple[int, int]] = set()
    for ev in events:
        if not ev.enemy.is_frost_drone:
            continue
        if ev.spawn_time > until_time or not ev.waypoints:
            continue
        x0, y0 = ev.waypoints[0][1], ev.waypoints[0][2]
        hover_end = ev.spawn_time
        for t_off, x, y in ev.waypoints[1:]:
            if math.hypot(x - x0, y - y0) <= 0.15:
                hover_end = ev.spawn_time + t_off
            else:
                break
        key = (round(x0), round(y0))
        if key not in seen:
            seen.add(key)
            zones.append((x0, y0, ev.spawn_time, hover_end))
    return zones
