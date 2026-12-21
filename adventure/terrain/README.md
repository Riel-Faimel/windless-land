# 地形生成（terrain-v2）

这份文档说明 `adventure/terrain/` 当前的实现。当前唯一注册的 generator 是 `terrain-v2`，包含草地、河流、湿地、小溪、江和海洋六种地形。地形不再是“按区块计算组成比例”，而是由一组世界坐标上的纯函数字段逐格决定。

模型依据、文献和取舍见 [`LITERATURE.md`](LITERATURE.md)。该文档第 1–10 节保留研究当时的建议和文献依据，文末“当前实现”附注记录实际接线的参数与仍未解决的问题。当前代码以本文、源码常量和文末附注为准。

## 单一根与因果分层

地形场的依赖图是：

```text
SeedTree -> PlateField -> ElevationField -> ClimateField
                                        \-> HydrologyField
SeedTree -> LatitudeLayout ----------------> ClimateField
```

规则如下：

- `SeedTree` 由世界种子和 generator ID 构造。generator ID 参与根键，因此同一种子在不同 generator 下会得到不同的世界。
- **空间根熵唯一归属 `PlateField`。** 在字段图中，`SeedTree` 只传给 `PlateField` 来派生板块位置、板块属性、板块 ID 和板块对 ID；`ElevationField` 不接收 `SeedTree`，它的内部细节噪声和边界细节噪声分别使用 `PlateSample.plate_key` 与 `boundary_key` 派生的键，而不是世界根。
- `WorldModel` 另外从同一个 `SeedTree` 派生一次 `LatitudeLayout`：五个纬度带的宽度和赤道位置是世界级配置，不是空间场、没有逐样本随机。`ClimateField` 接收高程场和这个预计算的布局；`HydrologyField` 接收高程场以及可选的 source/retention 回调。气候和水文都不直接接收种子，也不使用独立噪声。
- 逐格仲裁的 pair draw 和模块的视觉变体仍使用同一个根种子派生出的确定性 hash（`SeedTree.derive` / `GenerationContext.rand`）。它们用于选择与外观，不构成新的空间场，也没有另一套世界随机源。
- 每层都是**因果的**：上游决定下游，下游不反向影响上游。高程细节、气候和 D8 汇流都只读上游的纯函数结果，不读取已经生成的区块，也不依赖区块生成顺序。
- 地图是无限的。板块场按整数格坐标懒惰求值，没有全局板块表；任意坐标都可以直接采样。区块、D8 瓦片和各种采样缓存都是有界的纯 memoisation，逐出后重算结果不变。

`WorldModel` 把这条链组合起来，`sample(x, y)` 返回一个 `FieldSample`：带符号的 `elevation`，归一化到 `0..1` 的 `slope`、`temperature`、`humidity`、`flow`，以及归一化的风向向量 `wind_x`、`wind_y`。海平面是 `0`，高于 0 为陆地，低于 0 为海洋。

## 目录分层

| 目录 | 内容 |
|---|---|
| `root/` | 根熵派生和板块场：`SeedTree`、`PlateField`、板块样本、板块属性与边界类型。板块场是无限抖动 Voronoi 场。 |
| `fields/` | 纯字段：`ElevationField`（高程和坡度）、`LatitudeLayout`/`LatitudeBand`（种子派生的五带纬度布局）、`ClimateField`（温度、湿度、风、有效水分和 retention）、`HydrologyField`（固定瓦片 D8 汇流）、`WorldModel` 与 `FieldSample`。 |
| `modules/` | 地形模块协议和声明：`TerrainSpec`、`FieldBand`、`TerrainModule`，六种地形，以及四个水系统地形共享的 `WaterSystemTerrain` 基类。 |
| `selection/` | 逐格候选与裁决：字段生境带成员、区块/邻格支持、相合性矩阵、成对共享/排他仲裁，以及 `ChunkGenerator`。 |
| `core/` | 区块存储与生成基础设施：`Chunk` 与 tile 编码、生成上下文和 hash/噪声原语、地形注册表、generator 注册、`ChunkManager`（懒惰生成、可走性、出生点）。 |
| `display/` | 与 Qt 无关的显示元数据：每种地形的样式、四色变体调色板和涉水动画倍率。 |
| `tools/` | 只读预览和 `terrain-v1` 世界迁移工具。 |
| `tests/` | 根、高程、气候、水文、模块、选择、外观和迁移的单元测试。 |

`adventure.terrain` 的顶层只导出稳定的层边界和模块，字段内部实现留在各自子包中。

## 六个地形模块

所有地形都有 4 个视觉变体。tile 编码是 `terrain_id * 16 + variant`，变体由胜出模块的 `generate(ctx, x, y)` 决定，不参与生境和裁决。河、湿地、小溪、江四种水系统地形都继承抽象基类 `WaterSystemTerrain`，共享 4 个变体、基础权重 `1.00` 和按子类声明生成 `TerrainSpec` 的实现；基类本身不可注册。海洋不是水系统基类的子类。

| id | key | 名称 | 可走 | 基础权重 | `integrity` | `local_integrity` | 生境带 |
|---:|---|---|---|---:|---:|---:|---|
| 0 | `grass` | 草地 | 是 | 0.60 | 0.20 | 0.20 | elevation `[0, +inf)`，softness 0.08 |
| 1 | `river` | 河流 | 否 | 1.00 | 0.75 | 0.75 | elevation `[0.02, 0.85]`；slope `[0, 0.55]`；flow `[0.40, 0.55]` |
| 2 | `wetland` | 湿地 | 是 | 1.00 | 0.20 | 0.20 | elevation `[0, 0.35]`；slope `[0, 0.12]`；flow `[0.10, 0.50]`；humidity `[0.55, 1]` |
| 3 | `stream` | 小溪 | 是 | 1.00 | 0.50 | 0.75 | elevation `[0.05, 0.90]`；slope `[0.05, 1]`；flow `[0.28, 0.40]` |
| 4 | `great_river` | 江 | 否 | 1.00 | 0.75 | 0.75 | elevation `[0, 0.85]`；slope `[0, 0.70]`；flow `[0.55, 1.0]` |
| 5 | `ocean` | 海洋 | 否 | 1.00 | 0.75 | 0.75 | elevation `(-inf, 0]`，softness 0.08 |

表中未写 softness 的 `FieldBand` 都是硬区间（softness 0）。`FieldBand` 在区间内成员为 1；区间外以 smoothstep 在 softness 宽度内衰减到 0。一个地形的候选成员值是所有生境带成员值的乘积。草地和海洋在 elevation = 0 处都取值为 1，靠 softness 跨越海岸线。湿地的生境带保持原有组合：低地、缓坡、中低 flow 和高湿。

当前 flow 区间按 climate-source 模式校准，并改成不重叠的分档（只共享端点，端点是测度为零的边界）：

- `stream`：0.28–0.40
- `river`：0.40–0.55
- `great_river`：0.55–1.0

`LITERATURE.md` 第 1–10 节保留了研究当时的 0.28–0.60、0.38–0.70、0.44–1.0 重叠区间作为历史问题；当前代码已改为上述分档。改动 source、retention 或归一化参考值后，这三个区间需要重新校准。

### 相合性

相合性按 0.90（HIGH）、0.55（MEDIUM）、0.25（LOW）三档声明。每个模块只声明自己指向其他地形的方向；未列出的对为 0。配对时使用两个方向的较小值 `min(C_ij, C_ji)`，因此任一侧为 0 就是排他对，一侧低也会把共享强度压到低档。相合性只影响冲突对的决定偏置，不是区块组成或出现概率矩阵。

| 模块 | 声明的相合目标 |
|---|---|
| `grass` | `wetland`: HIGH，`stream`: HIGH |
| `river` | `wetland`: MEDIUM，`stream`: MEDIUM，`great_river`: MEDIUM |
| `wetland` | `grass`: HIGH，`stream`: HIGH，`river`: HIGH |
| `stream` | `grass`: HIGH，`wetland`: HIGH，`river`: HIGH |
| `great_river` | `river`: LOW |
| `ocean` | 无 |

例如 `stream -> river` 是 HIGH，但 `river -> stream` 是 MEDIUM，所以 `stream` 与 `river` 的配对强度是 MEDIUM；`river` 与 `great_river` 的配对强度是 LOW；`grass` 与 `river` 没有双向声明，因此是排他对。

## 字段细节

### 高程与坡度

`PlateField` 在边长 256 的整数格上放置一个抖动最多 42% 的板块种子，采样时检查 5×5 邻域。最近种子拥有该点；边界邻居取“到半平面距离最小”的板块，而非简单取第二近的种子。约一半板块是大陆板块，其余是大洋板块；板块还带有年龄、厚度和速度在 0.35–1 的运动向量。边界类型由两块相对运动在边界法向上的投影决定：汇聚为碰撞，张裂为裂隙，沿边界滑动为转换。

高程先由板块内部基准（大陆随厚度和年龄升高，大洋随年龄和厚度加深）开始，在靠近板块边界时按到边界的距离淡出，并叠加碰撞抬升或裂隙下沉；海岸细节使用无序板块对派生的噪声，碰撞带再叠加脊状细节。内部细节由板块自身派生的噪声决定。当前值最终限制在 `[-1, 1]`。坡度由高程的中央差分（步长 4 格）得到，映射为 `tanh(|grad| / 0.04)`。

### 气候：温度、湿度、风

- **温度**：只依赖 `y` 和世界级 `LatitudeLayout`，没有经度项或环绕。从赤道向南北两侧对称分为五带，顺序为热带 → 温带 → 寒带 → 极地 → 遥远之地；前四带宽度独立地在基准 `1024 × 16 = 16384` 格附近按 `±2%` 随机，每带一个独立 draw，遥远之地无限延伸。赤道 `c` 是热带带中心，在世界 y 上均匀取 `[0, 5 × 热带带宽)`；`y = 0` 不再是特殊点，可以落在任一带。海平面平台温度集中定义在 `latitude.py` 的 `PLATEAU_TEMPERATURES`，目前为暂定 v1 值，后续校准只需改这一处常量。相邻带的边界两侧做 smoothstep 过渡：半宽 = `TRANSITION_FRACTION × min(相邻两带宽度)`（极地/遥远之地边界取极地宽度）；`TRANSITION_FRACTION` 默认 0.15（建议可用 0.12–0.18，是游戏可读性参数而非观测常数），带内约保留 70% 平台，校验限制为不超过 0.25 以避免过渡重叠。海平面以上再按饱和递减 `0.65 * elevation / (elevation + 1)` 降温，最终限制在 `0..1`。
- `LatitudeLayout` 由 `SeedTree` 的 generator-aware 根键经四个独立宽度标签和中心标签一次性派生；`WorldModel.latitude_layout` 与 `ClimateField.latitude_layout` 持有同一不可变对象，采样时只做 O(1) 算术，不重新随机。`LatitudeBand` 提供 band key、中文显示名、平台温度和宽度，`band_at(y)` / `band_key_at(y)` / `temperature_at(y)` / `north_boundaries` / `south_boundaries` / `boundary_distances` 可查询带与边界。band key 是稳定的 `tropical`、`temperate`、`cold`、`polar`、`remote_lands`。
- **terrain-v2 兼容边界**：本次直接在 `terrain-v2` 上更新温度规则，不新增 `terrain-v3`，`SAVE_FORMAT` 和区块编码不变。已经生成的区块保留原 tile，不因本改动重算；旧世界之后新生成的区块使用新温度。当前六种地形模块的生境带不直接读取 `temperature`，但 `HydrologyField` 的 source 使用温度，因此新生成区域的 flow/河网可能与旧代码重新生成同一区块的结果不同。
- **风**：风沿大范围高程梯度由低处吹向高处。梯度用半径 512 格的中央差分，在 64 格世界对齐格点上预计算并插值；方向为单位向量。坡度降低风速（`slope = 1` 时保留 `1 - 0.75`）但不改变方向；梯度为零时风为 `(0, 0)`。风已进入 `FieldSample`，当前六种地形的生境带没有使用风。
- **湿度**：海洋格（`elevation < 0`）湿度为 1。陆地从采样点逆风回溯寻找海洋，每步 24 格，最多 64 步（共 1536 格）；每移动一格损失 `0.00035`，逆风回退时若相当于向前爬升则每单位爬升额外损失 `0.60`。回溯到达海洋时按累计损失返回，超出范围或遇到零风时用 `0.05` 的干燥回退值。湿度在 8 格世界对齐格点上计算，再双线性插值。

### 有效水分、源强与 retention

`ClimateField` 用同一位置的湿度 `H` 和温度 `T` 计算有效水分源强：

```text
source = clamp(H**2 - 0.30 * T, 0, 1)
retention = clamp(1 - 0.05 * (1 - H), 0, 1)
```

温度本身已经包含高程递减，所以不再额外加入高程项。source 是有效水分的**代理指标**，不是定量径流模型；`LITERATURE.md` §1 解释了这一方向性近似。湿度接近 1 时 retention 接近 1（湿润地区守恒），越干损失越大，避免对全部气候使用一个普适的固定衰减。

`ClimateField.source_strength` / `flow_retention` 直接使用气候值；给水文场接入的 `hydrology_source` / `hydrology_retention` 则把 source 和 retention 采样在 **16 格世界对齐格点**（`SOURCE_LATTICE_STEP = 16`）上再双线性插值。湿度本身仍保持 **8 格**（`HUMIDITY_LATTICE_STEP = 8`）的格点，因为地形的湿地生境需要在更细的尺度上读取湿度。16 格只用于 D8 瓦片的源强/衰减输入，不改变湿度生境。

### D8 汇流

`HydrologyField(elevation, source=None, retention=None)` 的约定：

- 不传 `source` 时走旧的单位源模式：每个陆地节点源强为 1，流量守恒，归一化参考值为 `4096`。
- 传入 `source` 时，回调返回**最终 source mass**（`0..1`），`HydrologyField` 不会再平方一次；归一化参考值改为 `1024`。
- `retention` 是可选的第二个回调（`0..1`），在节点把流量交给唯一的下游接收者之前按节点逐次作用；省略时默认 `1.0`。只传 `retention` 不传 `source` 是配置错误。
- 海平面以下的节点是出口，source/retention 回调不会在它们上面调用，输出恒为 0。

固定瓦片的几何：

- 瓦片边长 256 格（`HYDROLOGY_TILE_SIZE`），D8 节点间距 4 格（`HYDROLOGY_NODE_SPACING`）。
- 基础瓦片每轴 64 个节点间隔（含边界节点后是 65 个节点），每侧再加 8 个 halo 节点（32 格）。完整计算网格每轴 `64 + 2*8 + 1 = 81` 个节点。
- 瓦片锚点 64 格（`HYDROLOGY_TILE_ANCHOR`）：瓦片边界在 `-64 + k * 256`，原点位于一块瓦片内部。
- 每条边 16 格范围内与相邻瓦片做 smoothstep 交叉淡化（`HYDROLOGY_BLEND_CELLS = 16`）。
- 每个 `HydrologyField` 最多缓存 32 块瓦片的完整网格（`HYDROLOGY_TILE_CACHE_SIZE = 32`，按插入顺序逐出）。这只是缓存，不影响结果。

路由算法：

1. 只加载与采样点相交的瓦片；瓦片高程来自 `elevation` 的快速高程方法或 `sample(x, y).elevation`。
2. 用最小堆 priority-flood 填平封闭洼地。网格四周边界和海平面以下节点都是出口；填平后的洼地被提高 `1e-6`（`HYDROLOGY_DEPRESSION_EPSILON`），让平坦区域有确定的下坡路径。
3. 在填平后的表面上按固定邻居顺序选择最陡下降方向，平局保留先出现的方向。每个节点最多一个接收者，即 D8。
4. 按 priority-flood 的逆序累加流量：节点以自身 source 开始，交给接收者时乘上该节点的 retention。支流汇合时直接相加；因为只有一个接收者，流量不会复制到多个下游。
5. 陆地节点的输出是 `clamp(log1p(flow) / log1p(reference), 0, 1)`；海平面以下恒为 0。source 模式使用 1024，单位源模式使用 4096。

合理性、D8 单接收者的取舍、来源格和衰减的文献依据见 `LITERATURE.md` §1、§3、§4、§8。当前 `WorldModel` 已经把 `ClimateField.hydrology_source` 和 `hydrology_retention` 接入 `HydrologyField`；`LITERATURE.md` 文末附注记录了这一实施状态。

## 逐格选择与仲裁

生成器不再为区块计算地形组成比例，也不读取相邻区块的生成结果。对区块内的每个世界坐标格，流程是：

1. 从 `WorldModel.sample(x, y)` 取得七个字段值。
2. 对每个地形计算生境带成员 `membership`；成员为 0 的地形不是候选。
3. 对候选计算 claim：

```text
claim = base_weight
      * membership
      * (1 + integrity * overall_support)
      * (1 + local_integrity * local_support)
```

- `overall_support`：取周围 8 个区块，每个区块在固定的 5×5 采样点（偏移 2、5、8、11、14）上求该地形 `membership` 的平均，再按正交邻居权重 1、对角邻居权重 0.5 加权平均。当前区块本身不计入，也不读取这些区块已生成的 tile。
- `local_support`：当前格周围 8 个格子的 `membership` 平均。
- `integrity` 为 0 时跳过区块支持，`local_integrity` 为 0 时跳邻格支持。支持值全部来自纯字段函数，因此跨区块边界时也连续，不依赖区块生成顺序。

然后用成对仲裁从候选中选出一个胜者。每个候选对都独立进行：

- 将地形 id 较小的一方作为规范的第一方，保证候选列表顺序不影响结果。
- 配对强度为两个方向相合性的较小值。强度为 0 表示排他对：claim 高者胜；claim 相等时 id 小者胜。
- 强度大于 0 时，先算字段偏好 `field_favored = claim1 / (claim1 + claim2)`（总 claim 为 0 时取 0.5），再用 `SHARE_FLATTEN = 0.70` 把偏好向 50/50 压平：

```text
probability = 0.5 + (field_favored - 0.5) * (1 - 0.70 * strength)
```

- 用 `SeedTree.derive("terrain-arbitration", pair_low, pair_high, x, y)` 得到该格、该无序地形对的根派生 hash，再映射到 `[0, 1)`；draw 小于 probability 时第一方胜，否则第二方胜。
- 所有候选对都产生一个胜者，累计每个候选的胜场。胜场最多者获胜；平局先比 claim，再比地形 id（小者优先）。

“共享/排他”说的是**成对仲裁的偏置**，不是让两种地形同时占据一个格子：每个格子最终仍然只有一种地形。结果只依赖根种子、generator、坐标和候选声明，与候选顺序、区块划分和生成顺序无关。旧版 `terrain-v1` 的区块基础权重、整体性、相合性组成和 `min_share` 已经移除；模块接口也不再包含 `chunk_weight` / `cell_weight`。

## 工具

### ASCII 预览

```powershell
python -m adventure.terrain.tools.preview
python -m adventure.terrain.tools.preview --seed my-seed --x -32 --y -16 --width 96 --height 48
```

可用参数：`--seed`（默认 `terrain-v2-preview`）、`--generator`（默认 `terrain-v2`）、`--x`、`--y`、`--width`（默认 64）、`--height`（默认 32）。输出符号为：草地 `.`、河流 `R`、湿地 `w`、小溪 `s`、江 `J`、海洋 `~`。预览只读字段和生成器，不写存档。

### 迁移 `terrain-v1` 世界

```powershell
python -m adventure.terrain.tools.migrate_worlds
python -m adventure.terrain.tools.migrate_worlds --saves-dir saves --dry-run
python -m adventure.terrain.tools.migrate_worlds saves\worlds\my-world\world.json
```

`python -m adventure.terrain.tools.migrate_worlds` 的行为：

- 不传路径时扫描 `--saves-dir` 下的 `worlds/*/world.json`；`--saves-dir` 默认是应用的存档目录。也可以显式传一个或多个 `world.json` 路径。
- 只迁移 format 5、`chunkSize` 为 16、generator 为 `terrain-v1` 的世界；generator 已经是 `terrain-v2` 的世界会跳过。对 `terrain-v1`，格式或区块大小不符会报错；其他 generator 也会报错。
- 迁移时保留 `worldId`、`worldName`、`seed`、角色 `actorId`/`kind`/`name`/`steps`，把 generator 改为 `terrain-v2`，清空 `chunks`，并为每个角色重新定位：先在原位置 32 格范围内找最近的可走且未占用格，找不到时回退到 `find_initial_walkable`。角色顺序保持不变。
- 写入前先写临时文件 `<world.json>.terrain-v2.tmp`，用正常加载路径校验；成功后把原文件复制为 `<world.json>.terrain-v1.bak`，再替换原文件。`--dry-run` 只报告，不改文件、不写备份。
- 迁移会改变地形，旧区块全部丢弃；新位置按 `terrain-v2` 重新生成。建议在对应世界服务停止时运行，工具本身不检查运行中的进程。

## 测试

只跑地形测试：

```powershell
python -m unittest discover -s adventure/terrain/tests -v
```

只跑冒险游戏中央测试（世界、API、客户端、UI、进程等）：

```powershell
python -m unittest discover -s adventure/tests -v
```

一次跑两者（脚本会设置 `QT_QPA_PLATFORM=offscreen`）：

```powershell
.\scripts\test-adventure.ps1
```

地形测试覆盖：纬度布局的种子确定性、带宽范围与独立性、赤道范围和南北对称、五带顺序、无限遥远之地与 `y=0` 不特殊；板块场的确定性、无限坐标、边界邻居和边界类型、熵所有权；高程的板块内部/边界连续性和噪声键；气候的五带平台/连续边界/对称性、高程递减、风、湿度、source/retention 以及无区块依赖；D8 的洼地填平、汇流相加、source 不再平方、retention、瓦片交叉淡化、缓存、海平面以下输出为零且不调用 source；模块契约、生境、相合性和变体；逐格 claim、支持采样和仲裁顺序无关；显示元数据与迁移工具。

## 已知限制

以下限制在 `LITERATURE.md` 中有更完整的讨论和文献引用：

- **固定瓦片 D8 是视觉近似。** D8 只有八个方向，有格点偏差，不能表达坡面发散或三角洲分流；固定 256 格瓦片加每侧 8 节点（32 格）halo 的计算域仍然把计算域边界当出口，无法容纳任意长度的上游来水。
- **halo 不能补全上游流量。** 超出计算域的上游源被截断；边界之外没有全局汇流结果。
- **交叉淡化只遮接缝，不恢复流量。** 16 格交叉淡化让相邻瓦片的输出连续，但两侧各自截断的上游不同，淡化值不是完整的质量守恒解。当前这套“固定瓦片 + halo + 交叉淡化”组合没有经过水文学意义上的验证，只能当作工程近似。
- **priority-flood 会填平封闭洼地。** 封闭盆地湖泊/湿地可能在汇流场中消失；当前没有保存原始洼地掩膜。
- **高程是静态父场。** 河网是在已有地形上路由出来的，没有 stream-power 侵蚀或长期地貌反馈；不能说这些河谷是长期侵蚀形成的。
- **source 不是校准过的径流。** `H**2 - 0.30*T` 是有效水分的代理，只保证“更湿产流更多、更暖产流更少、极干为零”的方向性；flow 的归一化参考值、三档阈值和 `great_river` 的范围是按目标密度校准的游戏参数，不是物理常数。改动 source、retention 或归一化参数后，河网密度会整体漂移。
- **气候也是简化模型。** 温度是种子派生的五带台阶（边界 smoothstep 过渡）加高程递减，湿度只有逆风回溯和雨影近似，风是大范围高程梯度；没有季节、土壤、地下水或降水显式场。湿地生境是“低地 + 缓坡 + 高湿 + 中低 flow”的游戏化组合，不等于真实湿地分类；TWI、原始洼地掩膜和河道邻近性尚未实现。
- **河宽是离散档位。** 当前用小溪/河流/江的 flow 阈值分档，不按原始流量做连续水力几何河宽；`LITERATURE.md` §7 给出了 `w ∝ Q^0.5` 的建议，但当前没有实现连续宽度。

## 显示与涉水

`display/appearance.py` 只保存与 Qt 无关的元数据：每种地形的样式名、4 个 `(top, bottom)` 调色板和 `walk_animation_scale`。六种样式都有 4 个视觉变体，UI 按 `generator` 和 `terrain_id` 构建 pixmap，不包含地形规则。

草地、河流、江、海洋的 `walk_animation_scale` 为 1.0；**湿地和小溪为 1.8**。客户端在角色移动路径上读取经过格子的地形，取最大的倍率来拉长行走动画时长并放慢步态相位。这个倍率**只影响客户端动画**：服务端的位置、移动结果和时序完全不变，湿地和小溪在服务端仍按普通可走地形处理。`world.py` 中的移动、碰撞和存档不读取显示元数据。
