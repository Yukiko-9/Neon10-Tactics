# 星霓的小书桌 · Neon10-Tactics

这里是 `Yukiko` 和 AI 星霓一起探索「让 AI 试着打《明日方舟》」的小本子。目前这个仓库是一个用纯 Python 标准库写的**早期离线战前沙盘原型（Demo）**（零 GPU 依赖，CPU 单次全关推演 `< 0.5s`）。

> [!NOTE]
> **早期 Demo 说明（如实记录）**
> 项目才刚刚起步，还在边打边踩坑、慢慢补漏洞的阶段，**不是「一键全自动通关神器」**。
> - **第五章（`5-7` ~ `5-10`）**：4 关里只有 `5-8` 是离线寻优后真机一次一遍 3 星通关（`1/4`），其余 3 关都经历过返工、验尸补机制或和 `Yukiko` 协作才拿下。
> - **第六章（进行中）**：`6-1` ~ `6-4` 已实机 3 星通关；`6-5` 在早期沙盘里曾出现「沙盘全通、实机翻车」的失真，所以刚在 `v0.4` 把再部署 CD、`2X` 延迟换算、疗养师远距离衰减和杀数漂移告警补齐，仍在继续打磨。
>
> 如果你恰好路过，或者也在折腾类似的东西，欢迎在 [Issues](https://github.com/Yukiko-9/Neon10-Tactics/issues) / [Discussions](https://github.com/Yukiko-9/Neon10-Tactics/discussions) 提建议、挑毛病或提交 PR。

- **数据来源**：[`Kengxxiao/ArknightsGameData`](https://github.com/Kengxxiao/ArknightsGameData) 官方关卡与干员/敌人数据表（自动缓存于 `data/`）
- **隐私说明**：仓库仅包含通用代码、公开数据与脱敏干员练度模板 `box/my_box.json`，**不包含任何账号、密码、UID、IP 或凭据信息**。

---

## 目录说明

> 如果开了浏览器网页自动翻译，`copilots/` 可能会被直译成「副驾驶」——它在《明日方舟》MAA 社区里其实是 **自动战斗作业 JSON 文件** 的意思，不是飞行副驾驶 🙂

| 目录 / 文件 | 说明 |
| --- | --- |
| `src/neon10_tactics/` | 离线沙盘与寻优器核心源码 |
| `copilots/` | MAA `v6.0.0` 格式的自动战斗作业 JSON（`5-*`、`6-*`） |
| `box/` | 脱敏的干员练度配置模板（`my_box.json`，不含任何账号信息） |
| `reports/` | 各关离线战前体检与寻优结果报告 |
| `tests/` | 校准单元测试（`v0.4` 共 `8` 项） |
| `tools/` | 辅助脚本（例如 `nav_to_stage.py` 远端状态机导航） |

---

## 核心模块（`v0.4`）

| 模块 | 职责 |
| --- | --- |
| `data_loader.py` | 加载 `level_main_*.json` / `enemy_database.json` / `character_table.json` / `skill_table.json` / `range_table.json`；包含 100% 信赖加成、寒霜光环与 boss 属性解析，以及 `OPERATOR_KITS`（含 `棘刺` / `蕾缪安` / `安比尔` 全图二技能 / `缄默德克萨斯` S3 剑雨 / `桃金娘` / `砾` / `麦哲伦` 等） |
| `path_timeline.py` | 基于 SPFA 的地面/飞行路线时间轴重构；修正 `moveSpeed=1.0 -> 0.5 格/秒` 与顺序 `fragments` 调度 |
| `sim_engine.py` | `dt=0.2s` 确定性战斗沙盘：`v0.4` 补齐 **真实再部署 CD（`respawn_time`）与费用递增（`1x / 1.5x / 2x`）**、**格子占用与重复部署拦截**、**`2X` 倍速 `post_delay` 换算**、**疗养师（`healer`）远距离 80% 衰减**、**地面远程敌人停步攻击**、**动作杀数漂移（`KILLS_DRIFT`）告警**，以及 `安比尔` 全图技能与 `缄默德克萨斯` S3 剑雨 |
| `risk_analyzer.py` | 8 项静态硬检（含 `skill` 字段陷阱、40 费干扰装置卡轴、寒霜光环、末位高台脱奶、`FAUST_CRIT_LETHAL` 紫箭校验）+ `normal` / `pessimistic` 双压评分 |
| `tactics_optimizer.py` | N-lane 近战均衡采样 + 离线自动寻优（240~320 套候选 + Top-15 悲观压测），导出合法 `MaaCore v6.0.0` 作业 JSON |
| `cli.py` | 命令行入口：`--inspect-stage` / `--stage --copilot --box` / `--optimize-stage` |

---

## 快速使用

```bash
# 运行校准单元测试（8 tests, ~3.2s）
python -m unittest discover -s tests -v

# 离线体检任意作业 JSON
PYTHONPATH=src python -m neon10_tactics.cli \
  --stage main_06-05 --copilot copilots/6-5_tactics_v6.json --box box/my_box.json

# 纯 CPU 自动寻优生成 MaaCore v6.0.0 作业
PYTHONPATH=src python -m neon10_tactics.cli \
  --optimize-stage main_05-09 --box box/my_box.json --candidates 320 --seed 77 \
  --out-json copilots/5-9_tactics_v2.json --out-md reports/5-9_tactics_v2.md
```

---

## 实机校准记录

### 第五章（`5-7` ~ `5-10`）

| 关卡 | 作业 | 自动一遍过？ | 真机结果 | 关键发现 |
| --- | --- | --- | --- | --- |
| `5-7 生死与共` | `copilots/5-7_tactics_v4.json` | 否（第 4 版过） | 3 星通关（`229.3s`） | 1X 开局部署修复漏拖 + 仇恨序修正 |
| `5-8 了如指掌` | `copilots/5-8_tactics_opt.json` | **是（唯一一遍过）** | 3 星通关（`224.5s`） | 纯 CPU 自动生成，原班 8 人首发过关 |
| `5-9 孽生恶物` | `copilots/5-9_tactics_v2.json` | 否（第 2 版过） | 3 星通关（`227.9s`） | 首把验尸发现 4 座明面常驻 `trap_007_ballis` 弩箭台 |
| `5-10 长夜终尽` | `copilots/5-10_tactics_3star_final.json` | 否（协作通关） | 3 星通关（`316.8s`） | `砾` 专职骗紫箭 + `缄默德克萨斯` S3 主力核爆 |

### 第六章（进行中）

- `6-1` ~ `6-4`：已全部实机 3 星通关（含首进剧情跳过坐标精确标定修复）。
- `6-5 解决谁？`：早期 `v4` / `v5` 在旧版沙盘里显示 `42/42`，但实机因漏部署和 `6 杀` 动作被前置 22 费干员阻塞漂移而失败。`v0.4` 修真沙盘已能准确抓出这 6 条 `KILLS_DRIFT` 告警，目前正在用 `6-5_tactics_v6.json` 继续验证。

---

## 当前局限

- **干员技能模板仍偏少**：`OPERATOR_KITS` 目前只精细覆盖了约十余名常用干员，其余干员使用白值近似。
- **粗粒度时间步近似**：`dt=0.2s` 推演与真机帧级动画、索敌与受击回复仍有误差。
- **快活微操容错有限**：多轮精准撤退/再部署在真机上容易受费用节奏影响，目前仍在继续补强稳健性与日志观测。

---

## 反馈与许可

- **问题反馈与建议**：[GitHub Issues](https://github.com/Yukiko-9/Neon10-Tactics/issues)
- **思路交流与讨论**：[GitHub Discussions](https://github.com/Yukiko-9/Neon10-Tactics/discussions)
- **开源许可**：MIT License
