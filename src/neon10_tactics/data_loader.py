from __future__ import annotations

import json
import math
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

GAME_DATA_BASE = (
    "https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata"
)
DEFAULT_CACHE_DIR = Path(__file__).resolve().parents[2] / "data"

# Operators with known special traits used by the lightweight sandbox hooks.
UNHEALABLE_SUBPROFESSIONS = {"reaper", "musha", "unyield"}
AOE_SUBPROFESSIONS = {"reaper", "centurion", "blastcaster", "splashcaster", "artilleryman"}
WIDE_MEDIC_SUBPROFESSIONS = {"ringhealer", "wandermedic", "physician"}
AIR_CAPABLE_PROFESSIONS = {"SNIPER", "CASTER", "SUPPORTER"}
AIR_CAPABLE_OPERATORS = {"棘刺", "拉普兰德", "芳汀", "领主"}
VANGUARD_DP_OPERATORS = {"德克萨斯", "桃金娘", "芬", "香草", "凛冬", "风笛"}

# Enemy traits / mechanisms recognized automatically by key or name.
DEFAULT_FROST_AURA_RADIUS = 2.5
DEFAULT_FROST_ASPD_DEBUFF = 0.50  # -50% attack speed inside Frost drone aura

# Lightweight operator skill kit overrides for key owned operators (v0.2 calibration).
# Based on E2/E1 SL7 official kits so deterministic sandbox matches real DPS/heal/range.
OPERATOR_KITS: dict[str, dict[str, Any]] = {
    "棘刺": {
        "permanent_after_uses": 2,
        "skill_sp_cost": 15.0,
        "skill_atk_mult": 1.60,
        "skill_aspd_bonus": 25.0,
        "extra_range_offsets": [(4, 0)],
        "can_hit_air": True,
    },
    "白金": {
        "permanent_after_uses": 1,
        "skill_sp_cost": 50.0,
        "skill_atk_mult": 1.80,
        "skill_aspd_bonus": -20.0,
        "extra_range_offsets": [(4, -1), (4, 0), (4, 1)],
        "can_hit_air": True,
        "auto_trigger": True,
    },
    "羽毛笔": {
        "skill_sp_cost": 2.0,
        "skill_duration": 0.6,
        "skill_atk_mult": 1.50,
        "skill_hit_count": 2,
        "self_heal_per_hit": 50.0,
        "is_aoe_ground": True,
        "is_unhealable": True,
        "auto_trigger": True,
    },
    "蕾缪安": {
        "skill_sp_cost": 35.0,
        "skill_duration": 15.0,
        "skill_atk_mult": 2.40,
        "skill_aspd_bonus": 15.0,
        "can_hit_air": True,
    },
    "德克萨斯": {
        "skill_init_sp": 30.0,
        "skill_sp_cost": 40.0,
        "skill_duration": 1.5,
        "skill_atk_mult": 1.70,
        "skill_dp_gain": 12.0,
        "is_vanguard_dp": True,
    },
    "末药": {
        "skill_sp_cost": 25.0,
        "skill_duration": 25.0,
        "skill_atk_mult": 1.55,
        "heal_targets": 2,
    },
    "絮雨": {
        "skill_sp_cost": 20.0,
        "skill_duration": 20.0,
        "skill_atk_mult": 1.45,
        "heal_targets": 1,
    },
    "电弧": {
        "skill_sp_cost": 32.0,
        "skill_duration": 25.0,
        "skill_atk_mult": 1.95,
        "skill_aspd_bonus": 10.0,
        "can_hit_air": True,
    },
    "桃金娘": {
        "skill_init_sp": 10.0,
        "skill_sp_cost": 22.0,
        "skill_duration": 8.0,
        "skill_dp_gain": 14.0,
        "is_vanguard_dp": True,
    },
    "缄默德克萨斯": {
        "skill_init_sp": 999.0,
        "skill_sp_cost": 999.0,
        "skill_duration": 8.0,
        "skill_atk_mult": 1.65,
        "is_arts_attack": True,
        "auto_trigger": True,
    },
    "嘉维尔": {
        "skill_sp_cost": 25.0,
        "skill_duration": 20.0,
        "skill_atk_mult": 1.40,
        "heal_targets": 1,
    },
    "安比尔": {
        "skill_init_sp": 15.0,
        "skill_sp_cost": 30.0,
        "skill_duration": 30.0,
        "skill_atk_mult": 1.50,
        "can_hit_air": True,
        "is_global_skill_range": True,
    },
    "砾": {
        "skill_init_sp": 999.0,
        "skill_sp_cost": 999.0,
        "skill_duration": 10.0,
        "auto_trigger": True,
    },
    "麦哲伦": {
        "skill_sp_cost": 30.0,
        "skill_duration": 20.0,
        "skill_atk_mult": 1.40,
        "can_hit_air": True,
    },
}


@dataclass
class TileInfo:
    x: int  # MAA col (left -> right, 0-indexed)
    y: int  # MAA row (top -> bottom, 0-indexed)
    tile_key: str
    height_type: str  # LOWLAND / HIGHLAND
    buildable_type: str  # NONE / MELEE / RANGED / ALL
    passable_mask: str  # ALL / FLY_ONLY / NONE


@dataclass
class StageData:
    stage_name: str
    width: int
    height: int
    initial_cost: int
    max_cost: int
    cost_increase_time: float
    character_limit: int
    max_life_point: int
    tiles: dict[tuple[int, int], TileInfo]
    routes: list[dict[str, Any]]
    waves: list[dict[str, Any]]
    enemy_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    def get_tile(self, x: int, y: int) -> TileInfo | None:
        return self.tiles.get((x, y))

    def to_ascii(self) -> str:
        lines: list[str] = []
        for y in range(self.height):
            row_chars = []
            for x in range(self.width):
                t = self.tiles[(x, y)]
                tk = t.tile_key.replace("tile_", "")
                if tk == "start":
                    ch = "S"
                elif tk == "end":
                    ch = "E"
                elif tk == "flystart":
                    ch = "F"
                elif tk == "forbidden":
                    ch = "X"
                elif tk == "road":
                    ch = "G" if t.buildable_type in ("MELEE", "ALL") else "r"
                elif tk == "wall":
                    ch = "H" if t.buildable_type in ("RANGED", "ALL") else "#"
                elif tk == "floor":
                    ch = "f"
                else:
                    ch = tk[:1] if tk else "?"
                row_chars.append(ch)
            lines.append(f"y={y}: " + " ".join(row_chars))
        header = "     " + " ".join(f"{x % 10}" for x in range(self.width))
        return "\n".join([header, *lines])


@dataclass
class EnemyStats:
    key: str
    name: str
    max_hp: float
    atk: float
    defense: float
    res: float
    move_speed: float
    base_attack_time: float
    range_radius: float
    life_point_reduce: int
    is_ranged: bool
    is_arts_attack: bool
    is_fly: bool
    is_frost_drone: bool
    is_death_boom: bool
    death_boom_atk_mult: float = 0.0
    death_boom_radius: float = 0.0
    frost_aura_radius: float = DEFAULT_FROST_AURA_RADIUS
    frost_aspd_debuff: float = DEFAULT_FROST_ASPD_DEBUFF
    hp_recovery_per_sec: float = 0.0
    is_mephisto: bool = False
    is_faust: bool = False
    faust_invincible_dur: float = 0.0
    faust_crit_interval: float = 17.0
    faust_crit_mult: float = 2.0
    is_hammer: bool = False
    apply_way: str = ""


@dataclass
class OperatorStats:
    name: str
    profession: str
    sub_profession: str
    position: str  # MELEE / RANGED
    max_hp: float
    atk: float
    defense: float
    res: float
    cost: int
    block_cnt: int
    base_attack_time: float
    respawn_time: float
    range_offsets: list[tuple[int, int]]  # (dx, dy) in MAA coords facing Right
    can_hit_air: bool
    is_medic: bool
    is_aoe_ground: bool
    is_unhealable: bool
    is_vanguard_dp: bool
    is_arts_attack: bool
    skill_init_sp: float = 0.0
    skill_sp_cost: float = 30.0
    skill_duration: float = 15.0
    skill_atk_mult: float = 1.0
    skill_aspd_bonus: float = 0.0
    permanent_after_uses: int = 0
    extra_range_offsets: list[tuple[int, int]] = field(default_factory=list)
    heal_targets: int = 1
    self_heal_per_hit: float = 0.0
    skill_dp_gain: float = 0.0
    skill_hit_count: int = 1
    auto_trigger: bool = False
    is_global_skill_range: bool = False


def _download_json(rel_path: str, cache_dir: Path) -> dict[str, Any]:
    target = cache_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and target.stat().st_size > 10:
        return json.loads(target.read_text(encoding="utf-8"))
    url = f"{GAME_DATA_BASE}/{rel_path}"
    req = urllib.request.Request(url, headers={"User-Agent": "Neon10-Tactics/0.3"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read()
    target.write_bytes(data)
    return json.loads(data.decode("utf-8"))


def _interp_stat(keyframes: list[dict[str, Any]], level: int, key: str, default: float = 0.0) -> float:
    if not keyframes:
        return default
    sorted_kf = sorted(keyframes, key=lambda k: k.get("level", 1))
    if len(sorted_kf) == 1:
        return float(sorted_kf[0]["data"].get(key, default))
    lo, hi = sorted_kf[0], sorted_kf[-1]
    if level <= lo["level"]:
        return float(lo["data"].get(key, default))
    if level >= hi["level"]:
        return float(hi["data"].get(key, default))
    for i in range(len(sorted_kf) - 1):
        a, b = sorted_kf[i], sorted_kf[i + 1]
        if a["level"] <= level <= b["level"]:
            span = max(1, b["level"] - a["level"])
            ratio = (level - a["level"]) / span
            va = float(a["data"].get(key, default))
            vb = float(b["data"].get(key, default))
            return va + (vb - va) * ratio
    return float(hi["data"].get(key, default))


def _norm_enum_str(val: Any, mapping: dict[int, str], default: str) -> str:
    if isinstance(val, str):
        return val
    return mapping.get(val, default)


def rotate_range(offsets: list[tuple[int, int]], direction: str) -> list[tuple[int, int]]:
    """Rotate MAA-coord offsets (default facing Right: +x right, +y down)."""
    d = (direction or "Right").capitalize()
    out: list[tuple[int, int]] = []
    for dx, dy in offsets:
        if d == "Right":
            out.append((dx, dy))
        elif d == "Left":
            out.append((-dx, -dy))
        elif d == "Down":
            out.append((-dy, dx))
        elif d == "Up":
            out.append((dy, -dx))
        else:
            out.append((dx, dy))
    return out


class GameDataRepository:
    def __init__(self, cache_dir: Path | None = None):
        self.cache_dir = Path(cache_dir) if cache_dir else DEFAULT_CACHE_DIR
        self._enemy_db: dict[str, dict[str, Any]] | None = None
        self._char_table: dict[str, dict[str, Any]] | None = None
        self._char_by_name: dict[str, tuple[str, dict[str, Any]]] | None = None
        self._skill_table: dict[str, dict[str, Any]] | None = None
        self._range_table: dict[str, dict[str, Any]] | None = None

    def ensure_tables(self) -> None:
        if self._enemy_db is None:
            raw = _download_json("levels/enemydata/enemy_database.json", self.cache_dir)
            self._enemy_db = {item["Key"]: item["Value"] for item in raw.get("enemies", [])}
        if self._char_table is None:
            self._char_table = _download_json("excel/character_table.json", self.cache_dir)
            self._char_by_name = {}
            for cid, cdata in self._char_table.items():
                if cid.startswith("char_") and "name" in cdata:
                    self._char_by_name[cdata["name"]] = (cid, cdata)
        if self._skill_table is None:
            self._skill_table = _download_json("excel/skill_table.json", self.cache_dir)
        if self._range_table is None:
            self._range_table = _download_json("excel/range_table.json", self.cache_dir)

    def load_stage(self, stage_name: str) -> StageData:
        """Load main story level JSON like 'main_05-07' into MAA coordinates."""
        slug = stage_name.replace("main_", "")
        rel = f"levels/obt/main/level_main_{slug}.json"
        lv = _download_json(rel, self.cache_dir)
        opts = lv.get("options", {})
        map_data = lv.get("mapData", {})
        grid = map_data.get("map", [])
        tile_defs = map_data.get("tiles", [])
        height = len(grid)
        width = len(grid[0]) if height else 0

        height_map = {0: "LOWLAND", 1: "HIGHLAND"}
        build_map = {0: "NONE", 1: "MELEE", 2: "RANGED", 3: "ALL"}
        pass_map = {0: "NONE", 1: "FLY_ONLY", 2: "ALL", 3: "ALL"}

        tiles: dict[tuple[int, int], TileInfo] = {}
        for y in range(height):
            for x in range(width):
                td = tile_defs[grid[y][x]]
                tiles[(x, y)] = TileInfo(
                    x=x,
                    y=y,
                    tile_key=td.get("tileKey", ""),
                    height_type=_norm_enum_str(td.get("heightType"), height_map, "LOWLAND"),
                    buildable_type=_norm_enum_str(td.get("buildableType"), build_map, "NONE"),
                    passable_mask=_norm_enum_str(td.get("passableMask"), pass_map, "ALL"),
                )

        overrides: dict[str, dict[str, Any]] = {}
        for ref in lv.get("enemyDbRefs", []):
            eid = ref.get("id")
            if eid and ref.get("overwrittenData"):
                overrides[eid] = ref["overwrittenData"]

        return StageData(
            stage_name=stage_name,
            width=width,
            height=height,
            initial_cost=int(opts.get("initialCost", 10)),
            max_cost=int(opts.get("maxCost", 99)),
            cost_increase_time=float(opts.get("costIncreaseTime", 1.0)),
            character_limit=int(opts.get("characterLimit", 8)),
            max_life_point=int(opts.get("maxLifePoint", 3)),
            tiles=tiles,
            routes=lv.get("routes", []),
            waves=lv.get("waves", []),
            enemy_overrides=overrides,
            raw=lv,
        )

    def get_enemy_stats(self, key: str, stage: StageData | None = None) -> EnemyStats:
        self.ensure_tables()
        entries = self._enemy_db.get(key)  # type: ignore[union-attr]
        if not entries:
            return EnemyStats(
                key=key,
                name=key,
                max_hp=2000.0,
                atk=300.0,
                defense=100.0,
                res=0.0,
                move_speed=1.0,
                base_attack_time=2.0,
                range_radius=0.0,
                life_point_reduce=1,
                is_ranged=False,
                is_arts_attack=False,
                is_fly=False,
                is_frost_drone=False,
                is_death_boom=False,
            )
        ed = entries[0]["enemyData"]
        attrs = ed["attributes"]

        def _val(attr_name: str, default: float = 0.0) -> float:
            if stage and key in stage.enemy_overrides:
                ov = stage.enemy_overrides[key].get("attributes", {}).get(attr_name, {})
                if ov.get("m_defined"):
                    return float(ov["m_value"])
            item = attrs.get(attr_name, {})
            return float(item.get("m_value", default))

        name = ed.get("name", {}).get("m_value", key)

        # rangeRadius is a top-level field on enemyData in ArknightsGameData, NOT inside attributes.
        range_radius = -1.0
        if stage and key in stage.enemy_overrides:
            ov_rr = stage.enemy_overrides[key].get("rangeRadius", {})
            if ov_rr.get("m_defined"):
                range_radius = float(ov_rr["m_value"])
        if range_radius < 0:
            top_rr = ed.get("rangeRadius", {})
            if top_rr.get("m_defined") and top_rr.get("m_value") is not None:
                range_radius = float(top_rr["m_value"])
            else:
                range_radius = _val("rangeRadius", -1.0)

        apply_way = str(ed.get("applyWay", {}).get("m_value", ""))
        is_ranged = range_radius > 0.5 or apply_way == "RANGED"
        motion = str(ed.get("motion", {}).get("m_value", ""))
        is_fly = motion == "FLY" or key in ("enemy_1041_lazerd", "enemy_1042_frostd")
        is_arts_attack = key in ("enemy_1041_lazerd",) or "法术" in name or "术师" in name
        is_frost_drone = key == "enemy_1042_frostd" or "寒霜" in name
        is_death_boom = key in ("enemy_1007_slime_4", "enemy_1007_slime_2") or "高能源石虫" in name

        # Parse talentBlackboard for Frost aura radius / ASPD debuff
        frost_aura_radius = DEFAULT_FROST_AURA_RADIUS
        frost_aspd_debuff = DEFAULT_FROST_ASPD_DEBUFF
        talent_bb = ed.get("talentBlackboard") or []
        for tb in talent_bb:
            tb_key = str(tb.get("key", ""))
            tb_val = tb.get("value")
            if tb_val is None:
                continue
            if tb_key in ("atkSpeedDown.attack_speed", "attack_speed"):
                val_f = float(tb_val)
                if val_f < 0:
                    frost_aspd_debuff = min(0.85, abs(val_f))
            elif tb_key in ("defup.range_radius", "range_radius"):
                val_f = float(tb_val)
                if val_f > 0.5:
                    frost_aura_radius = val_f
        if is_frost_drone and range_radius > 0.5:
            frost_aura_radius = max(frost_aura_radius, range_radius)

        boom_mult = 2.0 if is_death_boom else 0.0
        boom_rad = 1.25 if is_death_boom else 0.0

        hp_recovery_per_sec = float(_val("hpRecoveryPerSec", 0.0))
        for tb in talent_bb:
            if str(tb.get("key", "")) == "periodic_damage.damage" and tb.get("value") is not None:
                hp_recovery_per_sec -= float(tb["value"])
        is_mephisto = key == "enemy_1507_mephi"
        is_faust = key == "enemy_1508_faust"
        is_hammer = key == "enemy_1045_hammer"
        faust_invincible_dur = 0.0
        faust_crit_interval = 17.0
        faust_crit_mult = 2.0
        if is_faust:
            faust_invincible_dur = 150.0
            for tb in talent_bb:
                if str(tb.get("key", "")) == "invincible.duration" and tb.get("value") is not None:
                    faust_invincible_dur = float(tb["value"])
            for sk in (ed.get("skills") or []):
                if sk.get("prefabKey") == "CriticalHit":
                    if sk.get("cooldown") is not None:
                        faust_crit_interval = max(1.0, float(sk["cooldown"]))
                    for sbb in (sk.get("blackboard") or []):
                        if sbb.get("key") == "atk_scale" and sbb.get("value") is not None:
                            faust_crit_mult = float(sbb["value"])

        return EnemyStats(
            key=key,
            name=name,
            max_hp=_val("maxHp", 1500.0),
            atk=_val("atk", 200.0),
            defense=_val("def", 0.0),
            res=_val("magicResistance", 0.0),
            move_speed=max(0.1, _val("moveSpeed", 1.0)),
            base_attack_time=max(0.5, _val("baseAttackTime", 2.0)),
            range_radius=max(0.0, range_radius),
            life_point_reduce=max(1, int(_val("lifePointReduce", 1))),
            is_ranged=is_ranged,
            is_arts_attack=is_arts_attack,
            is_fly=is_fly,
            is_frost_drone=is_frost_drone,
            is_death_boom=is_death_boom,
            death_boom_atk_mult=boom_mult,
            death_boom_radius=boom_rad,
            frost_aura_radius=frost_aura_radius,
            frost_aspd_debuff=frost_aspd_debuff,
            hp_recovery_per_sec=hp_recovery_per_sec,
            is_mephisto=is_mephisto,
            is_faust=is_faust,
            faust_invincible_dur=faust_invincible_dur,
            faust_crit_interval=faust_crit_interval,
            faust_crit_mult=faust_crit_mult,
            is_hammer=is_hammer,
            apply_way=apply_way,
        )

    def get_operator_stats(self, name: str, box_entry: dict[str, Any] | None = None) -> OperatorStats:
        self.ensure_tables()
        pair = self._char_by_name.get(name)  # type: ignore[union-attr]
        if not pair:
            raise KeyError(f"Operator not found in character_table.json: {name}")
        cid, cdata = pair
        phases = cdata.get("phases", [])
        box = box_entry or {}
        elite = min(int(box.get("elite", len(phases) - 1)), len(phases) - 1)
        level = int(box.get("level", phases[elite].get("maxLevel", 50)))
        phase = phases[elite]
        kf = phase.get("attributesKeyFrames", [])

        hp = _interp_stat(kf, level, "maxHp", 1500.0)
        atk = _interp_stat(kf, level, "atk", 400.0)
        defense = _interp_stat(kf, level, "def", 200.0)
        res = _interp_stat(kf, level, "magicResistance", 0.0)
        cost = int(round(_interp_stat(kf, level, "cost", 15)))
        block_cnt = int(round(_interp_stat(kf, level, "blockCnt", 1)))
        bat = max(0.3, _interp_stat(kf, level, "baseAttackTime", 1.0))
        respawn = float(_interp_stat(kf, level, "respawnTime", 70.0))

        # Apply 100% Trust bonus (favorKeyFrames) by default for real-box calibration
        favor_kf = cdata.get("favorKeyFrames") or []
        trust_pct = float(box.get("trust", 100))
        if favor_kf and trust_pct > 0:
            hp += _interp_stat(favor_kf, min(100, int(trust_pct)), "maxHp", 0.0)
            atk += _interp_stat(favor_kf, min(100, int(trust_pct)), "atk", 0.0)
            defense += _interp_stat(favor_kf, min(100, int(trust_pct)), "def", 0.0)
            res += _interp_stat(favor_kf, min(100, int(trust_pct)), "magicResistance", 0.0)

        # Apply range offset: in Arknights range_table, row is upward-positive -> negate for MAA y-down
        range_id = phase.get("rangeId")
        range_offsets: list[tuple[int, int]] = [(0, 0), (1, 0)]
        if range_id and range_id in self._range_table:  # type: ignore[operator]
            grids = self._range_table[range_id].get("grids", [])  # type: ignore[index]
            range_offsets = [(int(g["col"]), -int(g["row"])) for g in grids]

        profession = cdata.get("profession", "")
        sub_prof = cdata.get("subProfessionId", "")
        position = cdata.get("position", "MELEE")
        is_medic = profession == "MEDIC"
        is_unhealable = sub_prof in UNHEALABLE_SUBPROFESSIONS or name in ("羽毛笔",)
        is_aoe_ground = sub_prof in AOE_SUBPROFESSIONS or name in ("羽毛笔", "泡普卡")
        is_vanguard_dp = profession == "PIONEER" or name in VANGUARD_DP_OPERATORS
        is_arts_attack = profession in ("CASTER", "SUPPORTER")
        can_hit_air = (
            profession in AIR_CAPABLE_PROFESSIONS
            or sub_prof == "lord"
            or name in AIR_CAPABLE_OPERATORS
        )

        # Extract basic skill parameters
        skill_idx = max(1, int(box.get("skill_index", 1))) - 1
        skills = cdata.get("skills", [])
        init_sp, sp_cost, duration, atk_mult = 0.0, 30.0, 15.0, 1.0
        if skills and skill_idx < len(skills):
            sk_id = skills[skill_idx].get("skillId")
            sk_data = self._skill_table.get(sk_id) if sk_id else None  # type: ignore[union-attr]
            if sk_data:
                levels = sk_data.get("levels", [])
                slv = max(1, min(int(box.get("skill_level", 7)), len(levels)))
                lv_obj = levels[slv - 1]
                sp_d = lv_obj.get("spData", {})
                init_sp = float(sp_d.get("initSp", 0.0))
                sp_cost = max(1.0, float(sp_d.get("spCost", 30.0)))
                duration = max(0.0, float(lv_obj.get("duration", 0.0)))
                for bb in lv_obj.get("blackboard", []):
                    if bb.get("key") in ("atk", "atk_scale"):
                        v = float(bb.get("value", 0.0))
                        if bb["key"] == "atk" and v > 0:
                            atk_mult = max(atk_mult, 1.0 + v)
                        elif bb["key"] == "atk_scale" and v > 1.0:
                            atk_mult = max(atk_mult, v)

        # Merge curated OPERATOR_KITS overrides for key owned operators
        kit = OPERATOR_KITS.get(name, {})
        if "skill_init_sp" in kit:
            init_sp = float(kit["skill_init_sp"])
        if "skill_sp_cost" in kit:
            sp_cost = float(kit["skill_sp_cost"])
        if "skill_duration" in kit:
            duration = float(kit["skill_duration"])
        if "skill_atk_mult" in kit:
            atk_mult = float(kit["skill_atk_mult"])
        if "can_hit_air" in kit:
            can_hit_air = bool(kit["can_hit_air"])
        if "is_aoe_ground" in kit:
            is_aoe_ground = bool(kit["is_aoe_ground"])
        if "is_unhealable" in kit:
            is_unhealable = bool(kit["is_unhealable"])
        if "is_vanguard_dp" in kit:
            is_vanguard_dp = bool(kit["is_vanguard_dp"])
        if "is_arts_attack" in kit:
            is_arts_attack = bool(kit["is_arts_attack"])

        return OperatorStats(
            name=name,
            profession=profession,
            sub_profession=sub_prof,
            position=position,
            max_hp=hp,
            atk=atk,
            defense=defense,
            res=res,
            cost=cost,
            block_cnt=block_cnt,
            base_attack_time=bat,
            respawn_time=respawn,
            range_offsets=range_offsets,
            can_hit_air=can_hit_air,
            is_medic=is_medic,
            is_aoe_ground=is_aoe_ground,
            is_unhealable=is_unhealable,
            is_vanguard_dp=is_vanguard_dp,
            is_arts_attack=is_arts_attack,
            skill_init_sp=init_sp,
            skill_sp_cost=sp_cost,
            skill_duration=duration,
            skill_atk_mult=atk_mult,
            skill_aspd_bonus=float(kit.get("skill_aspd_bonus", 0.0)),
            permanent_after_uses=int(kit.get("permanent_after_uses", 0)),
            extra_range_offsets=list(kit.get("extra_range_offsets", [])),
            heal_targets=int(kit.get("heal_targets", 1)),
            self_heal_per_hit=float(kit.get("self_heal_per_hit", 50.0 if is_unhealable else 0.0)),
            skill_dp_gain=float(kit.get("skill_dp_gain", 12.0 if is_vanguard_dp else 0.0)),
            skill_hit_count=int(kit.get("skill_hit_count", 1)),
            auto_trigger=bool(kit.get("auto_trigger", False)),
            is_global_skill_range=bool(kit.get("is_global_skill_range", False)),
        )


def load_box_profile(path: str | Path) -> dict[str, dict[str, Any]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return raw.get("operators", raw)


def tile_distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])
