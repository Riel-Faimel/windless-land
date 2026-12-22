# P9 验收报告

日期：2026-12-23
分支/基线：`feature/ecology-p9`，起点 `main` `2eadb1a`（P0–P8 已合入）；打包修复：`feature/packaging-fix`，起点 `main` `fd578e4`

## 结论

- **功能验收：通过。** 并行 runner 的一次全量运行包含 **36 个模块、477 个 Python tests**，墙钟 **266.60s**（约 4 分 27 秒）；其中 34 个模块一次通过，2 个模块因并行 CPU 争用失败，**均已按 lead 要求只做单模块串行重跑并全部通过**。插件测试 **120 tests pass**（约 3.8s）。
- **性能验收：部分通过，不能标为无条件 P9 PASS。** 16 个活跃 local、362 个存储 agents（99 active / 263 inactive）的 P8 形状场景中，warm ticks 的 avg/median/p95/max 均低于 50ms；但 **cold first tick = 60.56ms > 50ms**。另一个把 16 个活跃区选为高密度区的压力变体（360 stored agents，220 active）warm p95 = 53.03ms、max = 70.41ms、cold = 118.34ms，也未达标。未隐藏这两个超预算结果。
- **打包/冻结：onefile 初次冒烟失败，packaging-fix 改用 onedir 后通过。** 原 onefile PyInstaller 构建成功但启动 `server` 时未创建 session 文件、未写出 Python 日志，进程停在启动错误对话框；用户报告窗口文本 “can not create temp”。后续 `feature/packaging-fix` 切换为 onedir，构建后 `dist\YamAdventure.exe` + `dist\_internal` 通过 binary v4 API 冒烟（`/api/world`、`/api/world/ecology`、`/api/shutdown`，server exit 0）；详见第 5 节保留的失败记录和修复结果。

因此：**Python/插件功能与二进制协议通过；稳态 warm 性能通过；frozen server API 冒烟通过（onedir）；cold-start 性能与 densest 压力变体仍保留为风险。**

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
