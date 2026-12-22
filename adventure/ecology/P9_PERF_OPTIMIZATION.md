# P9 生态 tick 性能优化记录

分支：`feature/ecology-perf`（基线 `fd578e4`）。本轮只改热路径和安全缓存，不改变 P5–P8 取食、繁殖、遗传、迁移、离线语义，不改 benchmark 的既有通过条件，不加 native。

## Benchmark 目标覆盖审查

`scripts/benchmark_ecology_tick.py` 的 `--target-agents 360` 是 **stored agents** 目标：

- block：stored 362，active 99 + inactive 263。
- densest：stored 360，active 220 + inactive 140。

所以默认两个场景没有覆盖 P0 的“约 360 个活动对象”。P2 初始目标在每个 local 有界（兔 4–10、鸟 2–6、狐 0–1），16 个 local 的初始自然密度上限约 272 active，达不到 360；P9 默认并不是 360 active 的验收。脚本新增 `--stress-active-agents 360`：

```powershell
python scripts/benchmark_ecology_tick.py --active-mode densest --stress-active-agents 360
```

它为 16 个活动 local 克隆现有 rabbit 记录（新稳定 ID、age=0、延迟繁殖，只发生在 setup）补到 360 active；不修改 tick 逻辑或通过条件，输出 `stress_added_agents` 与 `active_agents_end`（本轮为 140 / 360）。

## 优化点

- `Creature._fast_replace`：模拟内部已经校验过的 energy/age/movement 等更新不再走完整 dataclass `replace` + `__post_init__` 校验链（公开构造/加载仍用验证路径）。
- `CreatureAgentPool`：缓存稳定 ID 排序；add/remove 失效，update 保持顺序；按 creature ID 缓存 `seed_value`。
- `_simulate_life`：按 species 局部化 lifecycle/link/field/系数查询；`_life_link_ok` 从每 agent 重复扫描改为每 species 每 tick 一次；移除 pool 已排序结果上的重复 sort；`activity/foraging` 两个表型系数一次读取（genes 构造/出生后不可变）。
- `World._probe_creature_surface`：对 chunk 尚未生成的 cell 缓存 elevation-only 陆地代理结果（上限 16384，满了清空只影响速度）；一旦 chunk 存在仍走精确 terrain/entity 分支，避免陈旧地形。
- 未删除真实个体模拟，未改变事件概率/cadence/遗传/迁移/离线规则；P5–P8 定向测试在优化后通过。

## 结果（同一台 Windows/Python 3.13，60 ticks × 0.25s）

### 优化前基线（本轮复跑）

- block：cold 55.9ms；warm avg 17.7 / p95 27.3 / max 30.6；all max 55.9。
- densest：两次 warm avg 37.0–38.4、p95 49.0–54.5、max 56.5–78.9；cold 104.3–111.4。

### 优化后（机器无并发重任务时）

- block（stored362/active99）：cold **23.8ms**；warm avg **6.6** / p95 **11.7** / max **16.2**；all max 23.8 → 通过。
- densest（stored360/active220）：cold **47.8ms**；warm avg **13.6** / p95 **20.2** / max **27.4**；all max 47.8 → 通过。
- active stress（stored500/active360）：warm avg **21.9** / p95 **29.7** / max **34.7**；但 cold **73.6ms** > 50；warm 通过，all/cold 不通过。

### 并发负载注意

机器上同时有一个运行中的 adventure server/client（非本任务启动，不能停止）时，基准会明显变慢；相同并发条件下 baseline worktree 对照为：

- block baseline warm avg24.9/p95 33.8/max43.4 cold73.9 → optimized avg15.6/p95 24.7/max25.7 cold61.0。
- densest baseline warm avg49.4/p95 68.0/max70.1 cold166.5 → optimized avg33.1/p95 48.5/max60.8 cold124.6。

因此并发负载下 cold 仍可能超50，densest 在较慢的一次并发运行 max 也超50；不能把无并发结果当作永远保证。P0 目标最坏值/冷启动仍是残余风险，尤其 360-active 合成 stress 的 cold。

## 验证

- `test_ecology_p5 p6 p7 p8`：53 tests，36s（优化后）及重跑 56s，OK。
- `test_ecology_p2 p4b` + 一个 movement 确定性测试：25 tests，28s，OK。
- 未跑长全套（按 lead 要求）；本轮不含 P9 UI/打包/协议改动。
