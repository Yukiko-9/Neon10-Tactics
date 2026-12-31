# 星霓的小书桌 · Neon10-Tactics

这里是 `Yukiko` 和 AI 星霓一起探索「让 AI 试着打《明日方舟》」的小本子。目前这个仓库是一个用纯 Python 标准库写的**早期离线战前沙盘原型（Demo）**（零 GPU 依赖，CPU 单次粗粒度推演 `< 0.5s`），在 `v0.5.0` 里额外预留了可选的外部 30fps 确定性引擎校验接口（仅通过 CLI/NDJSON 通信，仓库本身不捆绑任何 GPL 引擎代码）。

> [!NOTE]
> **早期 Demo 说明（如实记录）**
> 项目才刚刚起步，还在边打边踩坑、慢慢补漏洞的阶段，**不是「一键全自动通关神器」**。
> - **第五章（`5-7` ~ `5-10`）**：4 关里只有 `5-8` 是离线寻优后真机一次一遍 3 星通关（`1/4`），其余 3 关都经历过返工、验尸补机制或和 `Yukiko` 协作才拿下。
> - **第六章（进行中）**：`6-1` ~ `6-4` 已实机 3 星通关；`6-5`、`6-7`、`6-8`、`6-9` 已在本地外部 30fps 引擎下通过 **6 剖面严格扰动压测（`6/6`）** 并经复核，**尚未完成实机验证**；`6-6` 为剧情固定编队关卡（`isTrainingLevel=True, isPredefinedCardsSelectable=False`），复核时发现旧脚本曾绕过预设编队锁，现已在 `risk_analyzer.py` 与外部校验端补上 `FIXED_SQUAD_MISMATCH` 硬拦截。
>
> 如果你恰好路过，或者也在折腾类似的东西，欢迎在 [Issues](https://github.com/Yukiko-9/Neon10-Tactics/issues) / [Discussions](https://github.com/Yukiko-9/Neon10-Tactics/discussions) 提建议、挑毛病或提交 PR。

- **数据来源**：[`Kengxxiao/ArknightsGameData`](https://github.com/Kengxxiao/ArknightsGameData) 官方关卡与干员/敌人数据表（自动缓存于 `data/`）
- **隐私说明**：仓库仅包含通用代码、公开数据与脱敏干员练度模板 `box/my_box.json`，**不包含任何账号、密码、UID、IP 或凭据信息**。
- **许可边界**：本仓库保持 100% 纯 MIT 许可的 Python 标准库代码；`--aue-bridge` 为完全可选的外部用户自备校验器路径，未纳入或分发任何 GPL 代码。

---

## 核心模块（`v0.5.0`）

| 模块 | 职责 |
| --- | --- |
| `data_loader.py` | 加载 `level_main_*.json` / `enemy_database.json` / `character_table.json` / `skill_table.json` / `range_table.json`；包含 100% 信赖加成、寒霜光环与 boss 属性解析，以及 `OPERATOR_KITS` |
| `path_timeline.py` | 基于 SPFA 的地面/飞行路线时间轴重构；修正 `moveSpeed=1.0 -> 0.5 格/秒` 与顺序 `fragments` 调度 |
| `sim_engine.py` | `dt=0.2s` 确定性战斗沙盘：含再部署 CD 与费用递增、格子占用拦截、`2X` 倍速 `post_delay` 换算、疗养师远距离衰减、地面远程停步攻击及杀数漂移告警 |
| `risk_analyzer.py` | **9 项静态硬检**（含 `skill` 字段陷阱、`FIXED_SQUAD_MISMATCH` 剧情固定编队锁、40 费干扰装置卡轴、寒霜光环、末位高台脱奶、`FAUST_CRIT_LETHAL` 紫箭校验）+ `normal` / `pessimistic` 双压评分 |
| `tactics_optimizer.py` | N-lane 近战均衡采样 + 纯 CPU 离线寻优，导出合法 `MaaCore v6.0.0` 作业 JSON |
| `external_verifier.py` | 可选的外部 30fps 确定性引擎 CLI / NDJSON 并行批处理池（支持 `--robust` 5 剖面与 `--strict` 6 剖面扰动压测） |
| `dual_optimizer.py` | 双引擎鲁棒寻优器：结合静态硬检与外部多核池，按基线与扰动剖面联合筛选稳健作业 |
| `cli.py` | 命令行入口：`--inspect-stage` / `--stage --copilot --box` / `--optimize-stage`（可选 `--aue-bridge` / `--robust` / `--strict` / `--workers`） |

---

## 快速使用

```bash
# 运行单元测试（15 tests）
python -m unittest discover -s tests -v

# 离线体检任意作业 JSON（仅用纯 Python 沙盘）
PYTHONPATH=src python -m neon10_tactics.cli \
  --stage main_06-09 --copilot copilots/6-9_tactics_v1.json --box box/my_box.json

# 可选：接入用户自备的外部 30fps 校验桥执行 6 剖面严格扰动压测
PYTHONPATH=src python -m neon10_tactics.cli \
  --stage main_06-09 --copilot copilots/6-9_tactics_v1.json --box box/my_box.json \
  --aue-bridge /path/to/aue_bridge --robust --strict

# 双引擎鲁棒寻优示例
PYTHONPATH=src python -m neon10_tactics.cli \
  --optimize-stage main_06-08 --box box/my_box.json \
  --aue-bridge /path/to/aue_bridge --fixed-squad --strict --candidates 60 --rounds 3 --workers 6 \
  --out-json copilots/6-8_tactics_v1.json --out-md reports/6-8_robust_report.md
```

---

## 实机与离线验证记录

### 第五章（`5-7` ~ `5-10`）

| 关卡 | 作业 | 自动一遍过？ | 真机结果 | 关键发现 |
| --- | --- | --- | --- | --- |
| `5-7 生死与共` | `copilots/5-7_tactics_v4.json` | 否（第 4 版过） | 3 星通关（`229.3s`） | 1X 开局部署修复漏拖 + 仇恨序修正 |
| `5-8 了如指掌` | `copilots/5-8_tactics_opt.json` | **是（唯一一遍过）** | 3 星通关（`224.5s`） | 纯 CPU 自动生成，原班 8 人首发过关 |
| `5-9 孽生恶物` | `copilots/5-9_tactics_v2.json` | 否（第 2 版过） | 3 星通关（`227.9s`） | 首把验尸发现 4 座明面常驻 `trap_007_ballis` 弩箭台 |
| `5-10 长夜终尽` | `copilots/5-10_tactics_3star_final.json` | 否（协作通关） | 3 星通关（`316.8s`） | `砾` 专职骗紫箭 + `缄默德克萨斯` S3 主力核爆 |

### 第六章（离线整备中，待实机复验）

- `6-1` ~ `6-4`：已实机 3 星通关（含首进剧情跳过坐标精确标定修复）。
- `6-5`（`copilots/6-5_tactics_v7.json`）：离线 `6/6` 严格扰动通过，待实机验证。
- `6-6`：剧情固定编队关卡（12 名预设干员），旧版自选队作业已移除，并新增 `FIXED_SQUAD_MISMATCH` 硬检防止再次绕过。
- `6-7`（`copilots/6-7_tactics_v1.json`）：离线 `6/6` 严格扰动通过（0 阵亡），待实机验证。
- `6-8`（`copilots/6-8_tactics_v1.json`）：离线 `6/6` 严格扰动通过（0 阵亡，最低血线 `60%`），待实机验证。
- `6-9`（`copilots/6-9_tactics_v1.json`）：离线 `6/6` 严格扰动通过（0 阵亡，最低血线 `85%`），待实机验证。

---

## 当前局限

- **干员技能模板仍偏少**：`OPERATOR_KITS` 目前只覆盖了约十余名常用干员，其余干员使用白值近似。
- **粗粒度时间步近似**：纯 Python `dt=0.2s` 推演与真机帧级动画、索敌与受击回复仍有误差，复杂关卡仍需外部 30fps 引擎或实机校准。
- **快活微操容错有限**：多轮精准撤退/再部署在真机上容易受费用节奏影响，目前仍在继续打磨稳健性与观测日志。

---

## 反馈与许可

- **问题反馈与建议**：[GitHub Issues](https://github.com/Yukiko-9/Neon10-Tactics/issues)
- **思路交流与讨论**：[GitHub Discussions](https://github.com/Yukiko-9/Neon10-Tactics/discussions)
- **开源许可**：MIT License
