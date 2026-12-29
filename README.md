# Neon10-Tactics (`Yukiko-9 × 星霓`)

轻量级、纯 Python 标准库编写的**《明日方舟》离线战前沙盘推演与自动寻优引擎 — 早期实验原型（Demo）**（零 GPU 依赖，CPU 单次全关推演 `< 0.5s`）。

> [!NOTE]
> **早期 Demo 声明（诚实披露）**
> 本项目目前刚刚起步，仍处于非常早期的原型验证（Demo）阶段，**并非成熟可用的「一键全自动通关神器」**。
> 在目前已实测的 4 个第五章关卡（`5-7` ~ `5-10`）中，**仅 `5-8` 实现了离线自动寻优后真机一次一遍 3 星通关（`1/4`）**：
> - `5-7`：经过 4 轮迭代才通关；
> - `5-9`：首把翻车，验尸补全 4 座常驻明面弩箭台机制后第 2 版通关；
> - `5-10`：纯离线基线仅 2 星，最终 3 星为人机协作（结合博士点拨「砾挡紫箭 + 异德核爆」）拿下。
>
> 欢迎大家在 [Issues](https://github.com/Yukiko-9/Neon10-Tactics/issues) / [Discussions](https://github.com/Yukiko-9/Neon10-Tactics/discussions) 吐槽指正、提建议或提交 PR，一起慢慢把它打磨好！

- **联合署名 / 彩蛋**：`Yukiko-9 × 星霓（Neon-10）`
- **数据来源**：[`Kengxxiao/ArknightsGameData`](https://github.com/Kengxxiao/ArknightsGameData) 官方关卡与干员/敌人数据表（自动缓存于 `data/`）
- **隐私承诺**：本仓库仅保存通用代码、公开数据缓存与脱敏干员练度模板 `box/my_box.json`，**不包含任何账号、密码、UID、IP 或凭据信息**。

---

## 核心模块（`v0.3`）

| 模块 | 职责 |
| --- | --- |
| `data_loader.py` | 加载 `level_main_*.json` / `enemy_database.json` / `character_table.json` / `skill_table.json` / `range_table.json`；修复顶层 `rangeRadius` 与 `talentBlackboard`（寒霜光环 `2.5` 格 / `-50%` 攻速）；接入 100% 信赖加成、`OPERATOR_KITS`（含 `桃金娘` / `缄默德克萨斯` / `嘉维尔`）以及 `hpRecoveryPerSec` / 梅菲斯特 / 浮士德 / 粉碎攻坚手属性解析 |
| `path_timeline.py` | 基于 SPFA 的地面/飞行路线时间轴重构；修正官方物理常数 **`moveSpeed=1.0 -> 0.5 格/秒`**；`v0.3` 修复 **顺序 `fragments` 调度** 与 `DISAPPEAR` / `WAIT_CURRENT_FRAGMENT_TIME` |
| `sim_engine.py` | `dt=0.2s`（默认 `max_time=450s`）确定性战斗沙盘：连续格距判定、永续技能（棘刺 S3 / 白金 S2）、羽毛笔自回/叠层、德克萨斯天赋 +2 费与剑雨眩晕、末药双奶、桃金娘开技零阻挡、**所有 `hidden=False` 明面常驻弩箭台（`trap_007_ballis`）`t=0` 激活**、梅菲斯特光环回血与浮士德隐匿/2000 紫箭/延迟弩炮、粉碎攻坚手 3 击眩晕 |
| `risk_analyzer.py` | 8 项静态硬检（含 `skill` 字段陷阱、40 费干扰装置卡轴、寒霜光环、末位高台脱奶、**`FAUST_CRIT_LETHAL` 浮士德 2000 紫箭承伤校验**）+ `normal` / `pessimistic` 双压评分 |
| `tactics_optimizer.py` | **N-lane（2~3 横路）近战均衡采样** + 离线自动寻优（240~320 套候选 + Top-15 `pessimistic` 压测），自动导出合法 `MaaCore v6.0.0` Copilot JSON（**永久固化 `SpeedUp` 在全员 `Deploy` 之后**，省略 `skill` 字段） |
| `cli.py` | 命令行入口：`--inspect-stage` / `--stage --copilot --box` / `--optimize-stage` |

---

## 快速使用

```bash
# 运行第 5 章校准单元测试（7 tests, ~2.9s）
python -m unittest discover -s tests -v

# 离线体检任意作业 JSON
PYTHONPATH=src python -m neon10_tactics.cli \
  --stage main_05-09 --copilot copilots/5-9_tactics_v2.json --box box/my_box.json

# 纯 CPU 自动寻优生成 MaaCore v6.0.0 作业
PYTHONPATH=src python -m neon10_tactics.cli \
  --optimize-stage main_05-09 --box box/my_box.json --candidates 320 --seed 77 \
  --out-json copilots/5-9_tactics_v2.json --out-md reports/5-9_tactics_v2.md
```

---

## 第五章 Sim-to-Real 校准成绩单（2026-12-29 真机实测）

| 关卡 | 作业 | 自动一遍过？ | 离线评估 (`v0.2` / `v0.3`) | 真机结果（100% 自有·零借人） | 关键发现 |
| --- | --- | --- | --- | --- | --- |
| `5-7 生死与共` | `copilots/5-7_tactics_v4.json` | 否（第 4 版过） | 静态 0 非法格 / 0 `LAST_DEPLOY_AGGRO_EXPOSED` | **完美 3 星通关**（`229.3s`，解锁 `代理指挥`） | 全员 1X 部署修复 99 费漏拖 + 仇恨序修正（`絮雨` 第 5 → `蕾缪安` 第 8 吃双奶） |
| `5-8 了如指掌` | `copilots/5-8_tactics_opt.json` | **是（唯一一遍过）** | **Score `85/100`** · `Normal PASS 53/53 (3/3 HP, 0 阵亡)` | **一把 3 星完美通关**（`224.5s`，解锁 `代理指挥`） | `tactics_optimizer.py` 纯 CPU 自动生成，原班 8 人零换人首发将死 |
| `5-9 孽生恶物` | `copilots/5-9_tactics_v2.json` | 否（第 2 版过） | `err=[]` · `Normal PASS 51/51 (3/3 HP, 0 阵亡, minHP 43%)` | **完美 3 星通关**（`227.9s`，解锁 `代理指挥`） | 首把验尸抓出 `predefines.tokenInsts` 中 **4 座常驻明面 `trap_007_ballis` 弩箭台**；反哺引擎后原班 8 人零换人三连冠 |
| `5-10 长夜终尽` | `copilots/5-10_tactics_3star_final.json` (10-op) | 否（人机协作） | 静态 0 非法格 / 全员显式 `costs` + `post_delay`（基线 `L5` `80/100`） | **完美 3 星通关**（`316.8s`，解锁 `代理指挥` & `5-11` / `H5-1`） | 离线基线 `L5` 为 2 星；最终 3 星结合博士 `Yukiko-9` 点拨「**`砾` E0 LV1 专职吃 2000 强化紫箭 + 精二 90 `缄默德克萨斯` S3 专职核爆**」+ 前 `120s` 零抓帧根治 `minitouch` 卡框 |

### `v0.3` 关键物理与工程校准收获

1. **顺序 `fragments` 调度修复**：同一 `wave` 下多个 `fragments` 必须按顺序累加 `t_cursor = t_frag + frag_span`，修复后 `5-7` / `5-9` / `5-10` 出生时间轴与真机误差 `< 5%`。
2. **明面常驻弩箭台（`hidden=False`）**：`5-9` 等关卡在 `predefines.tokenInsts` 中存在开局即射的 `trap_007_ballis`，必须从 `t=0` 激活模拟，否则离线寻优会排出「十字靶场阵」。
3. **浮士德强化紫箭与快活挡箭协同**：`enemy_1508_faust` 每 `17s` 对最后部署干员射出 `2000` 物理紫箭。实战验证「双奶保 `棘刺` 作常驻兜底底盘 + 快活（`砾` 专职骗箭 / `缄默德克萨斯` 主力核爆）分摊压力」是兼顾稳定与上限的最优解。
4. **部署期抓帧抢占避坑**：`MaaCore` + `minitouch` 在开局密集部署期应避免并发 `adb shell screencap + pull`（建议前 `120s` 零抓帧，之后每 `20s` 督战），以防划方向菱形框偶发失焦卡死。
5. **真机工程铁律**：`{"type": "SpeedUp"}` 永远放在全部 `Deploy` 之后、`SkillDaemon` 之前；省略 `opers[].skill` 并配合 `-NoFormation`。

---

## 当前局限与待完善（Demo 现状）

- **干员技能模板覆盖少**：`OPERATOR_KITS` 目前仅覆盖约 11 名自有主力干员，其余干员走简化白值近似。
- **粗粒度时间步近似**：物理/时间轴仍为 `dt=0.2s` 近似推演，与真机帧级动画、技力回复和索敌优先级仍有误差。
- **仅校准第五章**：目前仅在第五章（`5-6` ~ `5-10`）做过实机校准，其他章节的特殊机制尚未适配。
- **暂不支持自动快活微操**：快活切人、撤退再部署、骗箭等微操尚未纳入自动寻优搜索空间，目前仍需人工或人机协作介入。

---

## 反馈与交流

欢迎大家提出改进建议、Bug 反馈、新干员技能模板或新章节校准 PR：
- **功能建议 / Bug 反馈**：请直接提交 [GitHub Issues](https://github.com/Yukiko-9/Neon10-Tactics/issues)
- **思路交流 / 作业讨论**：欢迎前往 [GitHub Discussions](https://github.com/Yukiko-9/Neon10-Tactics/discussions)
- **联合署名**：`Yukiko-9 × 星霓（Neon-10）`（MIT License，自由开放共享）
