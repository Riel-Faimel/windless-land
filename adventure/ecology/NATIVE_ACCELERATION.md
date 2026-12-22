# 生态与地形 C++20 原生加速

分支：`feature/native-ecology`（基线 `main` `340f785`）。本文件记录 P9 之后新增的
可选 C++ 加速层；公开 API、`ECOLOGY_VERSION=5`、`SAVE_FORMAT=5`、事件概率、迁移、
离线语义和只使用 onedir 的打包方式保持不变。

## 1. Profile 边界与迁移内容

基线 block（stored 362 / active 99）的 tick-only cProfile 显示，Python tick 的主要
累计开销在：

- terrain elevation/slope 采样（agent 移动探路和 land estimate）：约占 profiled tick
  的 43%；
- `_simulate_life` 的 pass 1（代谢、取食、捕食、衰老/饿死）：约 31%；
- 移动/boids 的确定性 roll 与状态更新，以及每个 agent 的 `_fast_replace` 对象复制。

因此只将以下高 ROI 纯内核迁到 `adventure/native/_native.cpp`（C++20 + pybind11）：

| 原生接口 | Python 入口 | 职责 |
|---|---|---|
| `TerrainField(root_key)`，`elevation(x,y)` / `sample(x,y)` | `ElevationField.elevation` / `sample` | 根板块场、value-noise、elevation/slope；结果对同一 root 纯函数确定 |
| `life_pass(species, agents, forage_fields, now, dt_days, seconds_per_day)` | `EcologyManager._simulate_life` 第 1 段 | 按同一物种顺序做维持/活动耗能、真实 forage 消耗、捕食选择和能量、年龄、饿死/捕食更新 |
| `advance_pool(root_key, traits, agents, now, probe)` | `CreatureAgentPool.advance` | 每个 pool 的确定性 turn/direction/stride/cadence RNG、移动和 probe 阻挡；probe 仍是 Python 回调以保留 chunk/entity 语义 |
| `fast_replace(original, changes)` | `Creature._fast_replace` | 复制 frozen/slots dataclass 并只替换已校验 slot；不绕开 Python 构造/加载验证 |

不迁移：繁殖双亲选择与基因继承、鸟状态机与 boids、狐迁移、离线 catch-up、forage
再生、MessagePack。它们仍由 Python 驱动；native 只返回显式更新，由 Python 修改原有
`CreatureAgentPool` / `RegionState` / `ForageField`。没有第二份持久状态，也没有后台线程。

Python 参考实现在没有扩展时原样运行。native 不可用时不静默伪装：`adventure.native.status()`
给出 `mode="python-fallback"`、`importError` 和版本信息；服务器在
`YAM_NATIVE_DIAGNOSTICS=1` 时把该状态写入启动日志。

环境变量：

- `YAM_NATIVE=0`：强制纯 Python（测试/对照 benchmark）；
- `YAM_NATIVE=1`：加载失败时直接 `ImportError`，避免误以为在跑 native；
- 默认/未设置：导入 `adventure.native._native`，缺失或 ABI/DLL 加载失败则自动使用 Python
  fallback，并在 `status()` 中保留错误文本。

## 2. 构建、wheel 与冻结 exe

环境：Windows 11、CPython 3.13.9 x64、pybind11 3.0.1、setuptools 80.9.0、
MinGW-w64 g++ 15.1.0（`x86_64-w64-mingw32`，C++20）。扩展 ABI 后缀为
`cp313-win_amd64`。C++20 使用 `-O3 -ffp-contract=off`，并静态链接
`libstdc++`/`libgcc`/winpthread；产物仅依赖 `KERNEL32.dll`、`msvcrt.dll`、
`python313.dll`，无需把 MinGW DLL 放进 `_internal`。

```powershell
# 源码目录内构建并立即加载（开发用）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-native.ps1 -Inplace

# 生成 wheel（setuptools bdist_wheel，不依赖 PyPA build/wheel 包）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-native.ps1
# 产物：dist\yam_adventure-0.6.0-cp313-cp313-win_amd64.whl

# 当前环境安装（如果 site-packages 可写）
python -m pip install --no-deps --force-reinstall .\dist\yam_adventure-0.6.0-cp313-cp313-win_amd64.whl

# 可选：环境已安装 PyPA build 时，PEP 517 元数据也可用
python -m build --wheel --no-isolation
```

实际验证：`build-native.ps1 -Inplace` 与 `build-native.ps1` 均退出 0；wheel 内含
`adventure/native/_native.cp313-win_amd64.pyd`。本沙箱不允许写用户 site-packages，
所以普通 `pip install` 报 WinError 5；改用 `--target` 到独立目录验证了 wheel 内包可
导入且 `status()["mode"]=="native"`。本环境未安装 PyPA `build`/`wheel` 包，
`python -m build` 未实际执行；`setuptools.build_meta.build_wheel`（PEP 517 后端）已直接
验证成功，`scripts/build-native.ps1` 使用 setuptools 的 `bdist_wheel` 作为可重复的本地
构建路径。

PyInstaller 仍是 onedir：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-adventure-exe.ps1
python scripts\smoke-adventure-exe.py
```

`packaging/adventure.spec` 的 hidden imports 已加入 `adventure.native` 及其
`_native`/桥模块；打包脚本在 native 不可导入时提前失败。重建结果中
`dist\_internal\adventure\native\_native.cp313-win_amd64.pyd` 存在。freeze 后启动的
server 日志在 `YAM_NATIVE_DIAGNOSTICS=1` 下报告：
`native acceleration: mode=native available=True version=0.6.0+native.1 compiler=gcc/15.1.0`。
server API v4 冒烟、ecology v5 查询和 shutdown 均退出 0。

## 3. Parity、回退与测试

原生结果和 Python 参考实现共享同一输入/状态对象；严格的语义 parity 测试位于
[`../tests/test_native_acceleration.py`](../tests/test_native_acceleration.py)：

- `seed_value64` 对多种 UTF-8 长度与 `seeds.seed_value` 完全一致；
- elevation/sample 对整数、负数、大坐标、浮点坐标与 Python 参考逐点比较（容差 `1e-12`）；
  实测最大差 `1.7e-16`，整数/等价浮点路径完全相同；
- small（4×4 grid、1 active）/ medium（5×5 grid、4 active）/ large（10×10 grid、
  16 active + 48 inactive，360-active stress）场景，native 与强制 Python tick 的每一步
  结果和 `ecology.to_payload()` 完全相等；small 还覆盖 terrain 也回退的完整 fallback；
- native 连续运行两次、load 两份同源状态、以及 native 运行后保存再 load 的关键输出相等；
- 非法坐标、非法行元组、错误 probe 返回、缺失 `__slots__` / 错误字段名抛出异常而不崩溃；
- `YAM_NATIVE=0` 子进程返回 `python-fallback`；`NativeStatusTests` 不依赖扩展是否构建。

运行：

```powershell
python scripts\run_adventure_tests.py adventure.tests.test_native_acceleration --serial --timeout 300
```

执行环境里的沙箱临时目录 ACL 会干扰 `tempfile.TemporaryDirectory` 清理，本次用等价
的测试包装器（忽略清理时的 chmod 拒绝）执行；测试代码本身不包含该 workaround。

本轮定向回归（native 启用）：

- `test_ecology_p5/p6/p7/p8` + `test_elevation`：**67 tests OK，6.47s**；
- `test_hydrology`（使用 ElevationField 的下游地形采样）：**26 tests OK，1.71s**；
- `test_world`、`CreatureTickTests`、`test_wire`、`test_world_features`：**43 tests OK**
  （合并运行中；`test_api` 因最初新增 debug 字段的旧断言失败，已移除该字段并重跑
  `test_api`：**13 tests OK，11.69s**）；合并测试总耗时 36.3s；
- `test_native_acceleration`：**9 tests OK，2.91s**；
- **未跑**全量 477 tests、UI 交互测试、插件 120 tests、MSIX 安装；`test_api` 初次失败
  后仅单模块复验，不把它写成一次全绿的全量运行。

## 4. 性能结果（同一台机器、同一次对照）

命令（`YAM_NATIVE=0` 即纯 Python 路径；不加变量即 native）：

```powershell
python scripts\benchmark_ecology_tick.py --ticks 60
python scripts\benchmark_ecology_tick.py --ticks 60 --active-mode densest
python scripts\benchmark_ecology_tick.py --ticks 60 --active-mode densest --stress-active-agents 360
```

2026-12-23 本机 Windows 11，Python 3.13.9，12 logical CPUs，用户原有后台任务未停止，
未运行额外负载生成器；每场景 native 与 pure 各 60 tick、dt=0.25s，同一 session 内顺序
运行。setup 不计入 tick 预算。单位 ms。

| 场景（stored / active） | 路径 | setup s | cold first | warm avg | warm median | warm p95 | warm max | all max | 全部 tick ≤50 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| block（362 / 99） | Python | 3.757 | 51.961 | 12.274 | 12.069 | 18.316 | 24.297 | 51.961 | 否（cold） |
| block（362 / 99） | native | 0.472 | 12.699 | 5.693 | 5.645 | 7.166 | 9.505 | 12.699 | **是** |
| densest（360 / 220） | Python | 3.648 | 86.707 | 22.218 | 22.157 | 30.781 | 38.771 | 86.707 | 否（cold） |
| densest（360 / 220） | native | 0.461 | 23.494 | 10.768 | 10.639 | 13.980 | 16.310 | 23.494 | **是** |
| stress（500 / 360） | Python | 3.547 | 126.841 | 37.775 | 38.487 | 48.407 | 59.867 | 126.841 | 否（cold、max） |
| stress（500 / 360） | native | 0.442 | 32.177 | 13.437 | 13.403 | 16.522 | 18.393 | 32.177 | **是** |

这里数字来自 `scripts/benchmark_ecology_tick.py` 同源实现；`run_bench.py` 包装器只
绕过本次沙箱的临时目录清理权限问题，不改变计时逻辑。先前的纯 Python P9 记录中
block/densest 可达 23.8/47.8ms cold（无并发）；本轮同机对比下 Python 路径受当前
桌面负载影响更慢，native 路径仍全部达标，因此不把旧数字与当前数字混写。

本结果只覆盖该机器、该时段和这三组场景；不承诺任意并发负载下永远 ≤50ms。特别地，
鸟群状态机/boids、繁殖遗传、迁移和离线 catch-up 仍为 Python，属于后续可 profile 的
残余热点。native 只支持 Windows cp313 x64 的已编译 wheel；更换 Python 版本/架构需
重新构建。原生浮点运算不是对所有 Python 浮点路径逐位相同，elevation/slope 采用
`1e-12` 容差比较；已测生态轨迹和存档结果完全一致。
