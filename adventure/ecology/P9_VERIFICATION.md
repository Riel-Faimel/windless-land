# P9 验收报告

日期：2026-12-23
分支/基线：`feature/ecology-p9`，起点 `main` `2eadb1a`（P0–P8 已合入）；打包修复：`feature/packaging-fix`，起点 `main` `fd578e4`

> **后续更新**：性能优化 `feature/ecology-perf`（`9653444`，现行 `main` `28251a3`）已合入。原本的 block 与 densest 场景在优化后全部 tick 通过；新增的 360-active 合成 stress 的 warm tick 通过、cold 仍超过 50ms。性能最终数据与限制见文末 **§7**，不隐藏剩余风险。
>
> **再后续（C++20 native）**：`feature/native-ecology`（`414278c`，merge `485fc30`）已合入。可选 `adventure.native._native` 加速 terrain elevation/slope、life pass1、deterministic movement 与 fast_replace，完整 Python fallback 保留。Native 对照下 block/densest/360-active stress 三轮全部 60 tick（含 cold）≤50ms；例如 stress cold 从 126.8ms 降至 32.2ms，warm avg 37.8→13.4ms。详见 [`NATIVE_ACCELERATION.md`](NATIVE_ACCELERATION.md)。当前 native 未覆盖鸟状态机/boids、繁殖遗传、迁移、离线 catch-up、MessagePack；扩展仅在本机 cp313-win_amd64 构建验证。

## 结论

- **功能验收：通过。** 并行 runner 的一次全量运行包含 **36 个模块、477 个 Python tests**，墙钟 **266.60s**（约 4 分 27 秒）；其中 34 个模块一次通过，2 个模块因并行 CPU 争用失败，**均已按 lead 要求只做单模块串行重跑并全部通过**。插件测试 **120 tests pass**（约 3.8s）。
- **性能验收：初版部分通过，优化后更新见 §7。** 初版 16 个活跃 local、362 个存储 agents（99 active / 263 inactive）场景 warm 通过但 **cold first tick = 60.56ms > 50ms**；高密度变体（360 stored agents，220 active）warm p95 = 53.03ms、max = 70.41ms、cold = 118.34ms。`9653444` 的性能优化已把这两组场景全部 tick 压低到 50ms 以下；新增的 360-active 合成 stress 的 warm 通过、cold 仍超预算。未隐藏原始数字。
- **打包/冻结：onefile 初次冒烟失败，packaging-fix 改用 onedir 后通过。** 原 onefile PyInstaller 构建成功但启动 `server` 时未创建 session 文件、未写出 Python 日志，进程停在启动错误对话框；用户报告窗口文本 “can not create temp”。后续 `feature/packaging-fix` 切换为 onedir，构建后 `dist\YamAdventure.exe` + `dist\_internal` 通过 binary v4 API 冒烟（`/api/world`、`/api/world/ecology`、`/api/shutdown`，server exit 0）；详见第 5 节保留的失败记录和修复结果。

因此：**Python/插件功能与二进制协议通过；frozen server API 冒烟通过（onedir）；性能最终状态见 §7（natural block/densest 全部 tick 通过，360-active stress 的 cold 与并发负载仍为残余风险）。**

## 1. 全量 Python 测试（只跑一次）

命令：

```powershell
python scripts/run_adventure_tests.py --jobs 12 --timeout 900
```

结果：

- runner 发现并运行 **36 个测试模块**（`adventure/tests` + `adventure/terrain/tests`）
- 日志统计测试数 **477**
- 并行墙钟 **266.60s**
- 汇总：**34 passed, 2 failed**，runner 退出码 `1`
- 各模块日志目录：`.cache/test-runner/20261223-041900-21420/`
- 同次日志的各模块 duration 之和约 **2034.25s**（约 33.9 分钟）；与并行墙钟的比值约 **7.6×**。这是同一次运行中各模块耗时的串行等价估算，**没有再次跑一轮全量串行**。

### 两个并行失败及串行确认

| 模块 | 并行日志 | 失败 | 单模块串行重跑 |
|---|---|---|---|
| `adventure.terrain.tests.test_hydrology` | 54.51s | `test_one_real_tile_is_interactive`: `elapsed=10.971 > 5.0`（时间断言） | `PASS`，7.17s（run `20261223-042333-19400`） |
| `adventure.tests.test_entities_creatures` | 241.16s | `ClientParsingTests.test_client_parses_entities_and_creatures_from_a_view`: `refresh_view` 连接 `timed out` | `PASS`，156.22s（run `20261223-042347-22432`） |

重跑命令：

```powershell
python scripts/run_adventure_tests.py adventure.terrain.tests.test_hydrology --serial --timeout 900
python scripts/run_adventure_tests.py adventure.tests.test_entities_creatures --serial --timeout 900
```

两者单独运行均通过，判定为 `--jobs 12` 下 CPU 争用导致的时序 flake，不是本次功能回归；**没有修改测试断言来绕过**。并行 runner 后续可考虑失败后自动串行重试或降低重模块的默认 jobs。

## 2. 插件测试

命令：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test-adventure-plugin.ps1
```

结果：**120 tests / 120 pass / 0 fail**，约 **3.76s**（Node 输出 `duration_ms 3761.339`）。

## 3. P9 验收证据（引用现有测试，不重复大套测试）

以下模块均在上面的 36 模块全量运行中通过（两个 flake 已按上文串行确认）；数字来自 run 日志。

| 验收面 | 证据模块（tests） | 关键现有测试/说明 |
|---|---|---|
| 确定性 | `test_world` (22)、`test_entities_creatures` (32)、`test_ecology_p7` (17)、`test_ecology_p8` (11) | chunk generation seed/deterministic；`CreatureTickTests.test_tick_is_deterministic_for_same_seed_and_timestamps`；`test_default_birds_are_deterministic`；`test_offline_keeps_genes_and_is_deterministic_across_save` |
| 存档回放 / load roundtrip | `test_world` (22)、`test_world_store` (5)、`test_ecology_p5` (19)、`test_ecology_p6` (6)、`test_ecology_p7` (17)、`test_ecology_p8` (11) | `test_world.test_round_trip_preserves_all_actors_and_chunks`；p5 `test_save_round_trip_keeps_life_history_and_populations` / legacy migration；p6 `test_p6_selection_world_round_trips_on_current_schema`；p7 `test_p7_fields_save_and_roundtrip`；p8 interest save/load/prune、offline across save、v4 兼容 |
| 能量 / 承载量 / 繁殖 / 死亡 | `test_ecology_p5` (19)、`test_ecology_p6` (6)、`test_ecology_p7` (17) | p5 starvation/predation/birth/inheritance、default rabbit life cycle；p6 selection world round-trip；p7 bird energy/feeding/birth/small group |
| P7 鸟群 | `test_ecology_p7` (17) | 独立 seeds_insects guild、boids、飞行/停栖/取食、双亲繁殖、v1–v3 迁移 |
| P8 离线 / 迁移 / 兴趣持久化 / debug | `test_ecology_p8` (11) | lazy catch-up bounded、offline deterministic across save、fox migration conserving individual、interest payload save/load prune、v4 old payload compatibility |
| 二进制协议 | `test_wire` (12)、`test_api` (13)、`test_client` (13)；插件 120 tests | standard MessagePack vectors / malformed input；API media-type 415、invalid msgpack 400、empty body；client binary POST/response/error；Node wire vectors |
| 聊天 / API / 普通运行 | `test_chat` (10)、`test_api` (13)、`test_client` (13)、`test_world_features` (3) | chat radius 7、wire protocol、controller/world guard、client/session 集成 |

上述为**现有测试证据**；本轮没有为了 P9 新增大量测试，仅新增下面的小型性能 benchmark 脚本。

## 4. 独立性能 benchmark

新增脚本：`scripts/benchmark_ecology_tick.py`。它从 `performance` seed 的 10×10 local 区域池创建区域状态，选取 16 个活跃 local，再按目标总 agents 选 48 个非活跃 local；state setup 不计入 tick，第一笔 tick 单独记为 cold。测试环境为当前 Windows 机器、Python 3.13（`os.cpu_count()` 为 12）。

### P8 形状场景（block 16 active，约 360 stored agents）

```powershell
python scripts/benchmark_ecology_tick.py
```

- grid 10×10；`active_mode=block` 取左上 4×4＝16 个活跃 local，另选 48 个 inactive
- **stored agents = 362**（active 99，inactive 263，grid total 695）
- 60 ticks，dt=0.25s，setup 3.824s，结束时 active=16
- **cold first tick = 60.559ms（超过 50ms）**
- **warm (59 ticks)**：avg **19.042ms**，median **17.574ms**，p95 **34.251ms**，max **43.635ms** → warm 在 50ms 内
- all 60 ticks：avg 19.734ms，median 17.637ms，p95 34.251ms，max 60.559ms → all 不在 50ms 内

### 高密度活跃区压力变体（16 densest active）

```powershell
python scripts/benchmark_ecology_tick.py --active-mode densest --target-agents 360
```

- **stored agents = 360**（active 220，inactive 140，grid total 695）
- 60 ticks，dt=0.25s，setup 3.705s，结束时 active=16
- **cold first tick = 118.336ms**
- **warm**：avg **37.319ms**，median **36.382ms**，p95 **53.030ms**，max **70.411ms** → p95/max 超过 50ms
- all：avg 38.670ms，median 36.720ms，p95 53.030ms，max 118.336ms

这与 P8 阶段报告过的 “16 active/48 inactive、434 agents、avg ~10.8ms/p95 15.3ms” 不是同一次运行：本报告是独立脚本、独立区域选择/机器状态的结果；**没有复现旧报告数字，也没有把旧数字当作本轮通过证据**。稳态 block 场景达标，cold-first 与 densest 场景不达标，需如实保留。

## 5. 打包 / 冻结验收（含 packaging-fix 更正）

### 5.1 原 onefile 构建与失败记录（保留）

构建命令：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-adventure-exe.ps1
```

- PyInstaller 构建 **成功**，退出码 0
- 产物：`dist\YamAdventure.exe`，49,402,454 bytes，构建时间 2026-12-23 04:33:12
- 构建日志显示 `Build complete!`，PyInstaller 6.14.1；没有做 MSIX

冒烟命令（临时 world/session 在 `.cache/p9-smoke-*`）：

```powershell
dist\YamAdventure.exe server --save <temp>\world.json --session-file <temp>\session.json
```

- 未创建 session 文件
- `.cache/p9-smoke-*` 下没有任何 `server.log`/stdout/stderr 内容；`YAM_ADVENTURE_STDIO_LOG` 也未能写出日志
- 启动后进程停在启动错误窗口/未就绪（等待超时后已清理，无残留 `YamAdventure.exe` 进程）
- 用户报告窗口文本：**“can not create temp”**；从 exe 中可找到 PyInstaller bootloader 字符串 `Could not create temporary directory!` / `Failed to initialize security descriptor for temporary directory!`
- 当前 shell 的 `%TEMP%` = `C:\Users\LENOVO\AppData\Local\Temp` 存在，且 PowerShell 创建/写入临时目录成功

判断：失败发生在 **PyInstaller onefile bootloader 解包/创建临时目录阶段，或该环境的 temp/权限层**，早于 Python entrypoint 和 server 代码；因此不能确认冻结 API 或打包配置完全可用。未在 P9 时间内继续无限重试；需要后续排查（可用 onedir 构建或调整/排查 TEMP、ACL、杀软环境），或将 frozen 运行时验收作为发布阻塞项。**不把 frozen 运行声称为通过。**

### 5.2 packaging-fix：onedir 修复与复验

- 环境检查：`%TEMP%` 路径 34 字符、C 盘约 28GB 空闲、`icacls` 显示当前用户 `F` 权限，PowerShell 创建/写入临时文件成功；onefile 失败时没有产生任何 Python 日志，支持故障在 bootloader 解包阶段而非应用代码。
- 修复：`packaging/adventure.spec` 改为 PyInstaller **onedir**（`EXE(exclude_binaries=True)` + `COLLECT`）；`scripts/build-adventure-exe.ps1` 将 `dist\YamAdventure\YamAdventure.exe` 和 `_internal` 提升到既有启动路径 `dist\YamAdventure.exe` / `dist\_internal`，并在 `-Msix` 布局中包含 `_internal`。启动参数和 exe 名称不变。
- 重建命令：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-adventure-exe.ps1` → 退出码 0。
- `-Msix` 布局也已重建验证：退出码 0，`dist\msix\` 含 `YamAdventure.exe`、`_internal\`（64 条目）、`Assets\` 和 `AppxManifest.xml`；未签名、未实际安装 MSIX。
- 新产物：`dist\YamAdventure.exe` **2,577,343 bytes** + `dist\_internal\`（64 个条目，不再需要 onefile 临时解包）；旧 49.4MB onefile 被替换。
- 冒烟命令：`python scripts/smoke-adventure-exe.py`（可复现脚本，创建临时 world，启动 frozen server，调用二进制 API 并 shutdown）
  - `session apiVersion=4`
  - `GET /api/world 200 ok=True actors=1`
  - `GET /api/world/ecology 200 ok=True version=5`
  - `POST /api/shutdown 200 ok=True`
  - `server_exited=True exit=0`
- launcher 检查：以 `QT_QPA_PLATFORM=offscreen`、临时 `YAM_ADVENTURE_DATA_DIR` 启动 `dist\YamAdventure.exe`（manager 模式），8 秒后进程仍存活；由于 offscreen，未把“可见桌面窗口”当作已验证；未做交互式人工操作。

结论更正：**onedir frozen server 冒烟通过**；需要分发整个 `dist\YamAdventure.exe` 与其 `dist\_internal\` 目录，不能只拷贝 exe。onefile 原始失败记录保留，未隐藏。

## 6. 保留风险

1. **cold first tick = 60.56ms > 50ms**；densest 活跃区压力变体 p95/max 也超 50ms。稳态 block 场景通过，但不能写无条件 P9 PASS。
2. **并行 runner 的 CPU 争用**：`test_hydrology` 的 5s 时间断言和 `test_entities_creatures` 的 client 请求超时在 `--jobs 12` 下各失败一次，单模块串行均通过。未来可考虑默认更低 jobs、重模块串行或失败自动串行重试；本轮未改 runner，避免扩大范围。
3. **frozen exe**：原 onefile 冒烟失败已通过 onedir 修复；发布时必须同时携带 `_internal`，且本次只验证 server API 与 offscreen manager 启动，未做可见 launcher 交互或 MSIX 安装包。
4. **性能环境差异**：独立 benchmark 与 P8 旧报告（avg 10.8ms/p95 15.3ms/434 agents）数字差异较大；本报告保留所有实测值及脚本，不隐藏失败。
5. 全量测试只跑了一次并行运行；两个失败模块串行确认后未重新跑整套（遵循 lead 要求）。没有执行全量串行、MSIX 打包或 native 性能迁移。

## 7. 性能优化后的最终状态（`feature/ecology-perf` `9653444`，合入 `main` `28251a3`）

优化点见 [`P9_PERF_OPTIMIZATION.md`](P9_PERF_OPTIMIZATION.md)：`Creature._fast_replace`、`CreatureAgentPool` 排序/seed 缓存、`_simulate_life` 的每物种链接/草场/系数快路径、只对未生成区块的高程陆地代理做有界缓存。无 native、无行为/概率/迁移/离线语义改动。

### 目标覆盖审查

- `scripts/benchmark_ecology_tick.py` 原有 `--target-agents 360` 计的是 **stored agents**，不是 360 active。默认 block：stored 362 = active 99 + inactive 263；densest：stored 360 = active 220 + inactive 140。
- 16 个 local 的自然初始密度上限约 272 active，达不到 360；脚本新增 `--stress-active-agents 360`（在 setup 克隆 rabbits 到 360 active，延迟繁殖，不改变 tick/通过条件），作为过密度 stress 而不是自然人口样本。
- `--stress-active-agents 360` 下 stored 500 / active 360。

### 优化后实测（60 ticks × 0.25s，quiet）

| 场景 | cold first | warm avg / median / p95 / max | all ticks ≤50ms |
|---|---:|---|---|
| block（stored 362 / active 99） | 23.8ms | 6.6 / — / 11.7 / 16.2ms | 是 |
| densest（stored 360 / active 220） | 47.8ms | 13.6 / — / 20.2 / 27.4ms | 是 |
| active-360 stress（stored 500 / active 360） | 73.6ms（另一次 59.6ms） | 21.9 / — / 29.7 / 34.7ms | 否（仅 cold 超；warm 通过） |

并发运行用户游戏 server/client 时，基准显著变慢：block warm avg 15.6 / p95 24.7 / max 25.7 但 cold 61.0ms；densest warm avg 33.1 / p95 48.5 / max 60.8 / cold 124.6ms。并发下 worst-case 也不保证 ≤50ms。

### 验证与最终结论

- 优化后定向测试：`test_ecology_p5 p6 p7 p8` 53 tests OK（约 36s/56s 两次）；`test_ecology_p2 p4b` + `CreatureTickTests` movement determinism 25 tests OK（约 28s）。未在优化后再次跑 477 tests 全量；全量记录见 §1 优化前。
- P9 验收流程已执行完毕，功能、插件、二进制协议、onedir 打包冒烟通过（见 §1–§5）；性能方面，初始的 block/densest 超预算已由 `9653444` 修复，纯 Python 稳态达标。**仍不写“无条件/最坏情况保证”**：360-active 合成 stress 的 cold first tick、并发负载下的 cold/部分 max，以及并行测试 runner 的时间断言争用是保留风险。
- 最终交付物/运行方式：源码 `main` `28251a3`（本报告更新随后提交）；打包必须带 `dist\YamAdventure.exe` + `dist\_internal\`；测试可用 `scripts\test-adventure.ps1` / `scripts\run_adventure_tests.py --jobs N`（定向模块优先）。
