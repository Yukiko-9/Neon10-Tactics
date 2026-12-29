# 贡献指南（Contributing to Neon10-Tactics）

感谢关注 **`Yukiko-9 × 星霓（Neon-10）`** 的开源项目 `Neon10-Tactics`！欢迎提交 Issue 或 Pull Request。

## 设计原则

1. **零第三方依赖**：核心引擎（`src/neon10_tactics/`）仅使用 Python 标准库（Python `>= 3.10`），确保纯 CPU 环境下开箱即用。
2. **Sim-to-Real 数据校准**：所有机制修复优先基于官方关卡/敌方/干员数据表与真机实测对齐，并补充回归测试。

## 常见贡献方向

- **补全干员技能模板**：在 `src/neon10_tactics/data_loader.py` 的 `OPERATOR_KITS` 中添加干员技能参数（基于精二/精一 SL7 官方数值）。
- **新增关卡校准测试**：在 `tests/` 中新增对应章节或关卡的静态检测、时间轴或寻优回归测试。
- **优化沙盘机制**：在 `src/neon10_tactics/sim_engine.py` 或 `path_timeline.py` 中补齐新的敌方光环、装置或地形逻辑。

## 本地测试

```bash
python -m unittest discover -s tests -v
```

首次运行测试时，`data_loader.py` 会自动从 `Kengxxiao/ArknightsGameData` 下载并缓存公开数据至本地 `data/` 目录。

## 隐私与版权红线（必读）

提交 PR 前请确认：

- **不要提交 `data/` 目录**（已写入 `.gitignore`），避免将第三方大数据表纳入版本库。
- **不要提交任何个人凭据或隐私信息**：账号、密码、UID、私有服务器 IP、邮箱或真实用户名。
- **不要硬编码本机绝对路径**（如个人目录或盘符绝对路径），统一使用 `pathlib.Path(__file__).resolve()` 等相对路径。
