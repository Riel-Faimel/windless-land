# 冒险世界 · 通用角色与控制者

这是冒险游戏的原型：地形由纯字段逐格程序化生成并按需保存。当前 generator 是 `terrain-v2`，包含草地、河流、湿地、小溪、江、海洋、苔原、雪地、河滩九种地形。一个世界可以同时包含多个角色（人类或 AI），由不同的 **controller** 驱动。程序分成三个部分：

- **管理界面**（`python -m adventure`）：世界列表，新建/删除世界，启动/停止服务端和本地客户端；也提供“加入远程世界”入口（服务器地址、加入码、昵称、密码）。
- **服务端**（`python -m adventure.server`）：唯一持有可变 `World` 和存档的进程，提供本地 HTTP API。
- **客户端**（`python -m adventure.client`）：PySide6 桌面窗口。本地会话认领一个人类角色；远程账号会话使用登录得到的 controller 操作自己的账号角色。两者都通过 HTTP 读取视野并发送移动命令。

管理界面启动一个世界后，服务端先启动，随后打开一个客户端。这个客户端领取世界中第一个空闲的人类角色；新世界会预先带一个名为 `Human` 的角色。“添加玩家”会再打开一个客户端窗口；每个客户端领取一个空闲的人类角色，没有空闲角色时新建一个。关闭所有客户端后，本地服务端自动停止；“停止世界”或关闭管理界面也会停止所有进程。
管理界面启动的本地服务端监听 `0.0.0.0`，并在右侧显示可填写的局域网 `host:port`、加入码和防火墙提示。同一局域网的玩家点击“加入远程世界”：已有账号只需地址、昵称和密码，注册新账号还需要管理员显示的加入码。首次启动时 Windows 防火墙可能询问是否允许该端口。

![世界管理界面](../docs/screenshots/adventure-world-list.png)

![地形与多个角色共用同一世界](../docs/screenshots/adventure-worldgen-ai.png)

## 角色、控制器和命令

- **Actor（角色）**：持久化在存档里，具有稳定的 `actorId`、`kind`（`human` / `ai`）、名称、位置和步数。新世界预先带一个无账号的人类角色。
- **Controller（控制者）**：服务端在运行时发放的控制器。每个控制器通过随机 token 授权一个角色；人类客户端和 AI 智能体都走同一条控制链。会话文件里的 token 是本地 host token，只用于创建控制器、读取世界和停服。
- **Command（命令）**：`move`、`say`、`interact`、`inventory` 和 `inventory_move`。移动命令统一接受 `dx`、`dy` 和 `steps`（1–64）；移动会在地形或其他角色前停下，并返回结构化的 `blockedBy`。成功的 `say` 除显示 speech bubble 外还会写入附近公开聊天记录（见“附近公开聊天”）。人类和 AI 使用完全相同的命令路由、碰撞规则、物品栏和采集规则。
- **本地角色领取**：`POST /api/controllers` 仍可用显式 `actorId`/`reuse` 领取无账号的人类角色或本地创建的 AI 角色。账号角色不能通过 host token 显式抢占或 `reuse` 领取，必须走下面的账号 API。
- **账号**：`POST /api/accounts/register`（`joinCode`、昵称、密码、`kind`）首次注册；已有账号用 `POST /api/accounts/login`（昵称、密码），无需 join code。每账号每世界恰好一个角色，昵称大小写不敏感唯一；密码为随机盐 PBKDF2-HMAC-SHA256 verifier，不存明文。`POST /api/accounts/resume` 用持久 `resumeToken` 自动接管；`resume` 不轮换 token，password login/register 发新 token 并撤销旧 token，`logout` 撤销 token 和 controller 并隐藏角色。
- **在线状态**：账号成功后角色可见；任何 controller 正常请求在在线期间刷新心跳；显式 `POST /api/accounts/heartbeat` 可在已隐藏后恢复。默认 30 秒无心跳自动隐藏（可配置）；隐藏角色从公开快照、碰撞/生成和聊天听众过滤，停止接受普通命令。超时只隐藏、不撤销 controller；重启后所有账号角色初始隐藏，直到 login/resume/heartbeat。新 login/resume 总是撤销旧 controller。
- **世界隔离**：会话、AI 状态和事件都包含 `worldId` 和 `worldName`。`X-Adventure-World` 不匹配时，服务端在读写前返回 `409 WORLD_MISMATCH`。AI 账号凭据和绑定按世界记录：同一世界重启自动续接，切换世界必须重新 `adventure_login`（旧世界凭据不会被用来在新世界创建或恢复角色）。
- **多 AI**：插件为每个绑定的智能体保存独立绑定、watcher 和事件策略。每个智能体领取自己的 AI 角色；多个 AI 可以同时在同一个世界活动。
- **多人类**：本机可以打开多个客户端窗口；每个客户端领取一个空闲的人类角色，没有时新建一个。

## 地形生成（terrain-v2）

地形代码集中在 [`adventure/terrain/`](terrain/)。当前唯一注册的 generator 是 `terrain-v2`：世界从单一根熵派生板块场和高程，再按单向气候链 **年平均太阳能量 → 温度（海拔与海陆热力）→ 温度梯度风 → 海面水汽输送/地形抬升 → 湿度** 得到 `FieldSample.solar_energy`、`temperature`、`wind_x/wind_y`、`humidity` 等场，最后由高程、有效水分源强和 D8 汇流得到 flow。所有字段都是世界坐标上的纯函数，按需采样，地图无限延伸。**本轮不做气候反馈环。** 分层、参数、算法和限制见 [`terrain/README.md`](terrain/README.md)，模型依据和文献见 [`terrain/LITERATURE.md`](terrain/LITERATURE.md)。

- 九种地形：草地（id 0，可走）、河流（id 1，不可走）、湿地（id 2，可走）、小溪（id 3，可走）、江（id 4，不可走）、海洋（id 5，不可走）、苔原（id 6，可走）、雪地（id 7，可走）、河滩（id 8，可走）。河、湿地、小溪、江共享水系统地形基类。
- 苔原/雪地/河滩是独立的地形模块：每个模块声明自己的能量/温度/湿度/地形生境范围，样本不在范围内时 `membership == 0`，候选在 claim 前直接跳过。草地只接受温度 ≥0.45（软边至 0.40），寒冷/极地不再由草地占格；苔原/雪地/河滩用同一套太阳能量导出的温度和湿度场。真正的临河栅格邻接目前无法由纯字段生境带精确表达，河滩只是场条件近似。
- 生成器按单元格选择地形：每个候选的 claim 由生境带成员、`base_weight`、区块邻域 `integrity` 和邻格 `local_integrity` 支持相乘得到；支持值只从纯字段函数采样，不读取已生成区块。候选两两按相合性做共享/排他仲裁，最终每格仍只有一种地形。
- 不再按区块计算整体性、相合性组成或出现概率，也不存在区块生成顺序依赖。旧 `terrain-v1` 世界和迁移工具已删除，运行时只接受 `terrain-v2`。
- 预览使用 `python -m adventure.terrain.tools.preview`。

## 静态贴图管线（代码生成图）

- 静态地形与结构块不再由 UI 现画：`adventure/assets/terrain/<style>_<variant>.png`（九个 `TerrainAppearance.style` 各 4 个 palette 变体，36 个）和 `adventure/assets/structures/<kind>_<variant>.png`（wall 3、pillar 2、floor 4、rubble 4，共 13 个）是唯一来源，共 49 个透明方形 PNG。当前均为 128×128 的**代码生成图**，从旧程序化 painter 导出或由地形模块生成；外部 Kenney 像素素材因分辨率/画风不匹配已弃用，后续基于这套程序化绘制的视觉方向继续迭代（详见 [`assets/README.md`](assets/README.md)）。
- `adventure/sprites.py` 在启动构建画布时验证全部 49 个文件（存在、PNG、可读、方形、≥16 px、带 alpha），缺一不可且没有程序化 fallback，错误为 `SpriteAssetError`。随后每个文件按目标格像素大小预缩放并缓存：`CELL_SIZE × ceil(devicePixelRatio)`（DPR 1 时 30 px）；`paintEvent` 只画内存里的 `_tile_pixmaps`/`_structure_pixmaps`，不读磁盘。默认采样为 `smooth`（占位图的平滑缩放）；换像素画时把 `sprites.DEFAULT_SAMPLING` 改为 `"nearest"` 或给 loader 传 `sampling="nearest"`。
- 路径通过 `importlib.resources.files("adventure") / "assets"` 解析；`pyproject.toml` 的 package-data、`MANIFEST.in` 和 `packaging/adventure.spec` 的 `datas` 都打包这个目录（PyInstaller onedir 目标为 `adventure/assets`）。调色板/样式名和 `walk_animation_scale` 等显示元数据保留，UI 仍只导入 palette 的种类/数量和 appearance 元数据，不依赖结构/地形生成逻辑。

## 结构后层与荒原残垣（structures）

结构（ruin / structure block）是**独立于地形的后层**，不是地形模块，也不参与地形生成或仲裁。地形区块照原有流程生成完成后，`World._populate_chunk` 才调用 `StructureManager` 处理该区块；结构模块只读取最终地形 key、纯字段样本和占用格并返回结构块，不改写 terrain。结构物化后、实体生成前，`World` 会幂等清除结构格上的花草地变体（grass variant 2 → 既有无花 variant 1）并删除该格的 `_flower_regrowth` 待再生条目，避免花丛藏在结构块下仍可采集或再生；非结构格不受影响，存档格式不变。代码在 [`adventure/structures/`](structures/)，独立协议与限制见 [`structures/README.md`](structures/README.md)。

- **独立协议**：`StructureBlockSpec`（key、name、variants、blocking）和默认调色板（`wall` 残墙、`pillar` 石柱、`floor` 石板、`rubble` 碎石；前两者阻挡、后两者可走）；`StructureSpec` 声明 key、name、`seed_label`、每区块 `chance` 和允许引用的 `block_kinds`；`StructureModule` Protocol 只要求 `.spec` 和 `generate(ctx) -> sequence[BlockPlacement]`，模块必须纯粹确定（用 `ctx.unit(...)` 的 `SeedTree` 派生值，不用全局 RNG，可返回空）。`StructureRegistry` 校验唯一模块/块 key、spec 类型、可调用 generate 和引用块是否存在；`StructureContext` 提供 chunk 坐标、16×16 地形 key、`world_x/world_y` 转换、`field_sample`、`unit`、chunk-local `occupied` 和 `place` helper。`StructureManager` 按注册顺序逐模块用 `SeedTree.unit(seed_label + "/chunk", cx, cy) < chance` 掷骰，校验边界/重复/已知块/变体/与 actor 及先前模块不重叠后再原子写入 `StructureBlock` 缓存。
- **第一个模块 `ruined_foundation`（荒原残垣）**：9×7 残破石基，4 种朝向；一侧是始终完整的柱廊背墙（5 个石柱 + 4 段残墙，全部阻挡），其余墙段确定性 decay 成残墙/碎石/空缺，正面有 3 格门洞，核心 12 格石板和门洞通道始终可走，周围有稀疏碎石。只放在可走的草地/湿地（`grass`/`wetland`），不落在水或阻挡地形；actor 或先前结构占用的格直接留洞。频率常量 `RUINED_FOUNDATION_CHANCE = 0.06`（每区块约 6%；平均约 17 区块一处），可调；其他 decay/尺寸常量在模块顶部。本批只有这一种结构，没有 instances、地牢、任务、NPC 或美术重做。
- **World 接入**：`World.structure_manager`、`World.structure_registry`、`World.structures`（按 `(y, x)` 排序的 `tuple[StructureBlock, ...]`）只读；`World(structure_registry=...)`、`World.create/open_or_create/load(..., structure_registry=...)` 可注入注册表（测试用）；`world.structures_at(x, y)` / `world.blocking_structure_at(x, y)` 是按需物化区块的只读 helper。结构层先于实体层运行：`EntityManager.populate_chunk` 的占用集合为 actor 格 ∪ 结构格，树/石/树桩/树莓不会长在结构块上。区块首次 pop 会递增 revision 并随 `ensure_rect`/view 等保存；已 populated 的区块（含读档恢复的）绝不重掷或重生，第二次请求不改变 revision。
- **阻挡与快照**：`_probe_surface` 与 `_probe_creature_surface` 在已生成区块上同时检查 blocking 结构块、地形和实体；未生成区块仍只用高程陆地代理，tick 不会为结构生成区块。`view_snapshot` / `observation_snapshot` 顶层新增 `structures` 列表（仅矩形内、按 `(y, x)` 排序），每项恰好 `{"kind", "x", "y", "variant"}`；中心角色缺失时 observation 的列表为空。`world_snapshot` 不含 `structures`；`view.walkable` 仍只描述地形可走性（与既有实体约定一致），blocking 由服务端探测和 `structures` 列表表达。API 版本仍为 **v5**（additive 字段）。客户端已接入：`RemoteWorld.structures` 把可选顶层 `structures` 解析为轻量 `(kind, x, y, variant)` 对象元组并维护只读 `structure_count`（缺失或非法 payload 为空，不破坏 view；`fetch_map()` 仍返回原始 state，不更新这个缓存）。`GameCanvas` 在地形块之后、景物/实体/角色之前，按相机偏移从缓存贴图绘制可见结构块（`wall` 残墙、`pillar` 石柱、`floor` 低石板、`rubble` 散落碎石，含各自变体；当前为保留原程序化外观的占位 PNG），最后仍叠加太阳夜色渐变。M 键本地地图在原有标记层之下以紧凑标记显示结构块（`floor`/`rubble` 更淡），图例增加“残墙/石柱/石板/碎石”，信息栏追加 `结构 N`；不改变角色/实体/生物/玩家标记的既有优先级，也不把结构放进 `entities`。
- **第一版限制**：严格 chunk-local，模块只能写当前 16×16 区块；跨区块残垣尚未实现。没有运行时建造/拆除。完整说明见 [`structures/README.md`](structures/README.md)。

## 世界实体与生物

世界里有服务端权威的静态实体 **树（`tree`）**、**树莓丛（`raspberry_bush`）**、**碎石（`rock`）** 和 **木桩（`stump`）**，以及由区域生态（local 256×256 / macro 1024×1024）决定的生物 **兔子（`rabbit`）**、**鸟（`bird`）** 和 **狐狸（`fox`）**。静态实体由世界种子经 `SeedTree` 按区块惰性生成；生物由 `SeedTree` + 区域坐标确定性初始化，使用稳定的实体/生物 ID，同一 seed 的结果可复现。新世界会立即生成出生区块的静态实体，生物区域在 view/observe 登记兴趣时按需生成。

- 静态实体由 `EntitySpec` 模块声明驱动（地形、密度、变体数、阻挡、可采集、再生、生态角色）；`EntityRegistry` 校验唯一 key、变体数、地形、标记一致性及关联 `EcologyRegistry` 中的同 key 角色（默认 `DEFAULT_ENTITY_REGISTRY`）。默认模块：`tree`（4 变体，密度 0.012，仅 grass，阻挡、不可采）、`raspberry_bush`（3 变体，密度 0.010，grass/wetland，可走、成熟可采、60 秒再生）、`rock`（4 变体，密度 0.008，grass/wetland，阻挡、不可采）、`stump`（3 变体，密度 0.005，grass/wetland，阻挡、不可采）。可用 `World(entity_registry=...)` / `EntityManager(registry=...)` 注入自定义模块；`World.entity_registry` 只读访问。
- 树、碎石、木桩阻挡角色移动且不可采集；树莓丛可以穿过，只有成熟（`mature: true`）的树莓丛可以采集。`rock`/`stump` 已进入服务端实体、阻挡和 view/observe payload，并已在主画布和 M 键地图中绘制。
- 树莓丛被采集后变为摘净状态并记录墙钟再生时间 `regrowAt`，默认 **60 秒**后由 `World.tick(now)` 恢复成熟；再生秒数可通过 `RASPBERRY_REGROW_SECONDS` 或 `World(raspberry_regrow_seconds=...)` / `World.raspberry_regrow_seconds` 配置。采集/再生由实体 spec 的 `harvestable`/`regrows`/`regrowth_seconds` 分派，不按 kind 写分支。
- 采集的实体入口是 `World.harvest_for_actor(actor_id, now=None)`（从角色当前格起按顺序找）和逐格的 `World.harvest_entity_at(actor_id, x, y, now=None)`；两者都会在摘取前检查角色物品栏是否能容纳树莓，返回 `{"item": "raspberry", "count": 1, "source": {...}}` 或 `None`。`source` 是采摘后的实体 payload。按 E 的 `interact` 命令逐格调用实体 hook，并在命令结果里把来源整理为 `{"kind": "entity", "type": "raspberry_bush", ...}`，同时把树莓放进角色物品栏。
- 生物属于区域种群：P2 默认校准下，资源足够的 local 区域约承载 **4–10 只兔、1–3 对鸟（P7 为 2–6 只真实个体）**，macro 区域 **0–1 只狐**；资源不足（如全海区）时种群为 0。**不再按区块随机刷 0–2 只生物**。草和种子/昆虫 forage 区域场有有限 `G_max`、P0 版 logistic 再生和消耗接口。P4b 在**新区域创建时**用区域 RNG 和近似 `RegionHabitat` 调用 `sample_food_web`，区域实际保存的 `FoodWeb` 决定哪些 producer 建 forage 场、哪些 consumer 有人口/个体；后续激活、tick 和存档重载不重抽。默认尺度物种池为：local 的 `grass/seeds_insects/rabbit/bird`，macro 的 `grass/rabbit/fox`（由 `PopulationTraits.region_scale / forage_species / prey_species` 与食物声明闭包得到，不写死物种 key）。
- **P5 个体生命史**（grazer/predator）：new-look 兔/狐个体保存 `species`、`energy`（GEU）、`age`（天）、`genes`、`nextMoveAt`、`nextFeedAt`、`nextReproduceAt`、`lastUpdateAt`，同时保留 view/observe 原有 `id/kind/x/y/variant/facing/sequence` 字段。活跃 tick 扣 `EnergySpec.maintenance` 与按移动/活动基因缩放的 `activity`；草食者实际 `consume` 对应 ForageField 生物量，捕食者杀死并消耗同区域真实猎物（按实际 prey energy 与个体同化效率），并受已保存 FoodWeb link、取食上限和饥饿阈值约束。能量 ≤ 0 即死亡并从个体池/`populations` 移除，不会按旧 target 自动补位。只有两个**不同、年龄/能量/繁殖间隔满足**的同种亲本才繁殖，双方支付 `LifeHistoryTraits.reproduction_cost`，产下 `ReproductionSpec.litter_size` 个幼体（出生在亲本附近，`next_reproduce_at` 设为当前时间 + interval）。出生时按 `GeneSpec.inheritance`（PICK/BLEND）、可选 `LifeHistoryTraits.gene_combine` 与 `mutation_rate`/`mutation_sigma` 组合并变异，之后不再重抽；默认兔有 `activity/foraging`，狐有 `activity/hunting`。`LifeHistoryTraits` 提供同化效率、初始能量/年龄、觅食上限、休息/移动 activity、繁殖成本等数据；默认兔同化 0.05、狐个体同化 0.8、兔/狐繁殖成本 5/20 GEU。**P6 校准**：兔 8 日龄成熟、10 日 interval；狐取食间隔 0.75 天、饥饿阈值 0.3×max_reserve、`metabolic_scale=2.5/23`（仅缩放 P5/P6 个体维持+活动耗能，P0/P2 的 `EnergySpec` 与 `PopulationTraits.daily_demand` 容量声明不变）。
- **P6 可遗传行为表型**：`LifeHistoryTraits.gene_effect_floor/span` 把任一 0..1 基因映射为表型系数 `floor + span*g`（默认 0.5→1.5）；`activity` 缩放活动耗能、草食取食上限与捕食频率，`foraging`/`hunting` 缩放同化效率。`gene_effect_span=0` 可用于无选择对照；表型不是按物种 key 分支。默认变异率保持 P5 的 0.02/0.04，未上调；受控多代实验显示资源受限时 `foraging` 高值频率上升，缺失该等位基因的中性 locus 不随之上升，小种群（6 头）仍由漂变/奠基者效应主导（无目标补位、无强制收敛）。
- **P2 的 0.35/day 与 P5 的关系**：`RABBIT_TURNOVER_RATE=0.35/day` 仍是 P2 初始承载量/初始播种的容量校准输入（使 macro 狐初始目标为 0–1），不是 P5 的真实出生率；进入 P5 后真实繁殖由年龄、能量、两亲本和 interval 决定。`PopulationTraits.efficiency` 仍用于初始容量估算；个体取食使用 `LifeHistoryTraits.assimilation_efficiency`（兔 0.05 为草→兔同化；狐 0.8 为真实猎物能量的同化）。种群总数 `populations` 对兔/狐同步为存活个体数；P5/P6 历史阶段的鸟代理已由 P7 升级，当前 `populations["bird"]` 也是存活个体数（初始按 P2 的 1–3 对目标播种 2–6 只）。
- 兔/狐移动仍使用确定性游荡代理（P5 不替换移动实现），但觅食/捕食、饥饿/休息、繁殖和死亡由同一个中央生命史调度器按活跃 local 区域推进。**P7 鸟**改为独立真实个体：只吃已有 FoodWeb 的 `seeds_insects` 区域 ForageField（不碰草/兔/狐，也不是狐的猎物；不再支持 legacy 无 web fallback），消耗真实种子/昆虫场并按 P0 logistic 再生；`EnergySpec` 的维持/activity、飞行（`flight_activity_fraction=1.0`）、取食（0.6）和停栖（0.25）成本由 `FlockTraits` 数据驱动，能量≤0 饥饿死亡且不补位。`FlockTraits` 以邻域半径、分离半径/权重、对齐/凝聚/归巢/游荡权重实现每只鸟的真实 boids 移动，速度节奏沿用 `MovementTraits`；中央调度器按能量分数和计时驱动 `perched/flying/foraging` 状态，飞行可越过任意地形，但 home/perch 点始终取有效陆地点（近似地形约束）。鸟有两个不同成熟亲本、能量/年龄/间隔、P5 同款 PICK/BLEND 继承与突变的真实繁殖；`max_group_size=6` 只限制继续出生、不补位，形成 2–6 只小群。新增 `Creature` 字段 `flockId/homeX/homeY/perchX/perchY/state/stateUntil`（兔/狐不设置，payload 形状不变）。鸟可飞越任意地形；生物不阻挡角色；地面代理不会在 tick 中生成新区块（已生成区块使用真实地形/树检查，未生成区块使用纯高程陆地代理）。
- **P8 核心离线/迁移**：`World.tick(now)` 只对**活跃 local 区域**做完整 P5/P6/P7 个体模拟：view/observe 请求矩形登记兴趣，TTL 默认 60 秒（可配置），最多 16 个活跃 local 区域（可配置），超出按最近兴趣确定性淘汰。非活跃区不再永远冻结，而是**懒粗推进（lazy catch-up）**：区域再次被激活、或作为 macro 狐迁移的宿主/候选被探测时，按保存的 `updatedAt` 时间差执行一次有界粗更新（forage 整段再生，存活 agents 的闭合代谢/真实取食/有限捕食，合格成对亲本每位至多一胎；最多 `offline_agent_budget=128` agents、至多 `offline_max_births_per_region=16` 只新生、至多 `offline_max_predation_kills_per_region=8` 次捕食）。不逐 0.25s 回放、不按 target 补位；灭绝不复生；保留 agents 和真实基因，不重抽、不强行收敛。宏观众多未触碰区域保持存档状态，不做全图每 tick 扫描。`EcologyConfig` 还可设置 `predator_migration_cooldown_seconds=1800`。`World.tick` 返回新增 `offlineRegionsAdvanced/offlineAgentSteps/offlineBirths/offlineDeaths/offlinePredationKills/predatorMigrations`。
- **P8 macro 狐迁移**：狐仍只占 0–1 个 macro 单位、仍只吃真实 `rabbit`（不是鸟）。若宿主 local 没有可达真实兔（或 macro web 无 rabbit→fox link），且冷却已过，就在同一 macro 的 local 候选中按距离/坐标确定性查找有真实兔、兔承载量>0 且没有其他 macro 狐的宿主；目标 local 不存在时按需生成、保留其新抽样 web、不重抽既有 web。迁移移动原狐个体（ID/能量/年龄/基因不变，只改宿主坐标与 `macro.homeLocal`），不复制、不双计数；同步 macro/local populations；无合适宿主则留在原处并按 P5 规则可能饥饿死亡，无 target 补位。`migrationCooldown` 写入 macro 存档。`EcologyManager.debug_summary()` 只读返回 active/inactive regions、offline catchups/agent steps/births/deaths、migration 数、interest sequence/evictions 等摘要；通过只读 `GET /api/world/ecology` 暴露，不触发模拟、登记兴趣或写盘。
- **P8 兴趣持久化**：`InterestTracker` 的 records（`x/y/lastAt/sequence`）、TTL、cap、sequence 和累计 evictions 写入 `ecology.interest`；读档时按当前 clock prune，超限恢复时按同一确定性顺序淘汰。可调用 `EcologyManager.clear_interest()` 清空。`updatedAt` 也写入每个已模拟 region。真实服务端进程运行 `WorldSimulation` 后台线程（默认每 0.25 秒 tick，最多每 15 秒保存一次，停服时最终保存）；`World` 本身不启动线程。
- 区域生态通过 `World.ecology` 访问（`EcologyConfig` / `World(interest_ttl_seconds=..., max_active_local_regions=..., ecology_clock=..., ecology_config=..., ecology_registry=...)` 配置）：`region_state(RegionKey)`、`region_habitat(RegionKey)`、`carrying_capacity(region, species)`、`active_local_regions()`、`consume_forage(region, forage_key, amount)`、`scale_registry(scale)`、`scale_species_keys(scale)`、`registry`、`to_payload()`、`debug_summary()`、`clear_interest()`。`RegionState.food_web` 是保存的 `FoodWeb`，`RegionState.habitat` 是运行时的近似 `RegionHabitat`。`EcologyConfig(food_web_config=FoodWebConfig(...))` 可调整未来区域的 P4 抽样。`World` 也提供 `active_local_regions()`、`register_interest_rect(...)` 和 `consume_forage(...)` 的便捷入口。区域状态由稀疏确定性高程采样估计陆地/草场/habitat（elevation/slope 来自样本；temperature 取 field_model 的 `ClimateField.temperature(区域中心)`；humidity/flow 是陆地比例粗代理；wind 为 0；地形只近似为 grass/wetland/ocean），不为了估计资源生成整区区块或逐格模拟。
- 花丛再生通过 `World.add_tick_listener(callback)` 接入同一个 tick 循环（`World` 初始化时已注册）；回调签名是 `callback(world, now) -> int | bool`，返回状态变化数量。其他周期系统也应使用这个机制，不要另起线程。
- `view` 和 `observation` 快照顶层有 `entities`、`creatures`、`structures` 列表，只包含该视野/观察区域内的项（结构项恰好 `{kind, x, y, variant}`）；两个请求都会登记对应矩形的区域兴趣。两者还包含顶层 `chat` 列表，见下方“附近公开聊天”；顶层 `solar` 是按当前请求/位置派生的本地太阳时（见“经度太阳时与昼夜”）。`world` 快照保持原来的字段，不带 `solar` 或 `structures`。

## 附近公开聊天

- **`say`**：继续使用原有文字校验、speech bubble 和 revision 递增行为。成功 say 时，服务端向每世界有序的全局聊天记录追加一条消息并立即保存。消息公共字段为 `id`、`at`、`actorId`、`name`、`kind`、`text`、`x`、`y`；其中 `name/kind/x/y` 是发送时角色快照，之后改名或移动不会改写旧消息。
- **听众与半径**：发送时按 Chebyshev（切比雪夫）距离计算 `audience`，所有距离 `<= CHAT_RADIUS = 7` 的角色（含说话者本人）都收到这条消息，即说话者周围 **15×15** 的方形范围。`audience` 是发送时固定快照，只保存在存档记录中并为 view/observe 过滤使用；对外快照不返回 `audience`。
- **数量上限**：每世界最多持久化 `CHAT_HISTORY_LIMIT = 200` 条，超过时丢弃最旧消息；`id` 是每世界从 1 开始递增的整数，重载后继续。`view_snapshot` / `observation_snapshot` 的顶层 `chat` 是该 center actor 在 audience 中的最近 `CHAT_SNAPSHOT_LIMIT = 50` 条，按时间/id 正序；说话者自己的消息也在其中。`observation_snapshot` 的中心角色不存在时 `chat` 为空列表。
- **读取**：`World.chat` 返回按顺序排列的只读 `ChatMessage` 元组；常量从 `adventure.chat` 或 `adventure.world` 导入。

## 经度太阳时与昼夜

- `adventure/solar.py` 只使用标准库，全部是无状态纯函数。`SOLAR_DAY_SECONDS = 1440.0`（一昼夜 = 24 个现实分钟，为游戏节奏加速）、`SOLAR_YEAR_DAYS = 365.2422`、`SOLAR_YEAR_SECONDS = SOLAR_YEAR_DAYS * SOLAR_DAY_SECONDS`（按地球日/年比例缩放的游戏季节年）、`AXIAL_TILT_DEGREES = 23.44`（黄赤交角）、`CELLS_PER_SOLAR_HOUR = 1024.0`（1 个宏观区域列 = 15° 经度 = 1 太阳时）、`LONGITUDE_PERIOD_CELLS = 24576.0`（24 列经度绕行一周后重复）。这些是游戏尺度约定，不是对真实地球尺度的断言。
- 本地相位 `phase = ((epoch / SOLAR_DAY_SECONDS) + (x / LONGITUDE_PERIOD_CELLS)) % 1.0`：0 = 本地午夜，0.5 = 本地正午；向西/向东只改变相位与本地时刻，不改变纬度、赤纬或昼长。日出/日落不再固定为 0.25/0.75，而随纬度与季节变化（赤道春/秋分仍是 06:00/18:00）。`epoch` 是服务端快照的绝对时间基准（ecology 时钟使用的 Unix 秒），**不存在**每世界可变的 `is_day`、phase 或季节字段；每个请求/位置都从当前时间重新派生。
- 季节由 `season_angle = tau * (epoch / SOLAR_YEAR_SECONDS) mod tau` 给出，`epoch = 0` 是北半球春分（**不是真实公历对齐**）。太阳赤纬 `decl = asin(sin(23.44°) * sin(season_angle))`（度，北正），始终在 ±23.44° 内；北半球夏至在 1/4 年、冬至在 3/4 年。太阳高度（旧称 elevation，实际存的是其正弦）用真实几何：`H = tau * (phase - 0.5)`，`sunElevation = sin(lat)*sin(decl) + cos(lat)*cos(decl)*cos(H)`，其中 `lat` 北正南负；在赤道且赤纬 0 时退化为原来的 `sin(tau*(phase-0.25))`。`daylight` 仍在太阳高度 -0.12..+0.12 之间 smoothstep 0..1；`period` 仍在 ≤ -0.12 时 `night`、≥ +0.12 时 `day`、其间 `twilight`（语义不变）。
- `dayLengthHours = 24 * acos(-tan(lat)*tan(decl)) / pi`（几何地平线、太阳高度 0° 的日出到日落），`sunriseLocalHour` / `sunsetLocalHour` 以本地太阳时表示并关于本地正午对称；它们与 `daylight`/`period` 使用的 ±0.12 阈值带不是同一概念。极昼返回 `dayLengthHours = 24`、极夜返回 `0`，两者 `sunriseLocalHour`/`sunsetLocalHour` 均为 `None`（payload 中为 `null`）；恰在极点上春/秋分的退化情形按极限取 12 小时（06:00/18:00）。`longitudeDegrees(x)` 绕回 `[0, 360)`；`localHour` 在 `[0, 24)`；`localClock` 向下取整到分钟并格式化成 24 小时制 `HH:MM`（`00:00`..`23:59`）。
- `SolarSnapshot.sample(epoch, x, latitude_degrees=0.0)` 是 frozen dataclass，只保存 `epoch`、`x`、`latitude_degrees`（北正，校验在 [-90, 90]）；其余全部纯函数派生。`sample_at(x)` 在同一 epoch **和同一纬度**重采样任意其他列，`advance(seconds)` 保持纬度并在新 epoch 重新派生季节/赤纬，`daylight_at(snapshot, x)` 是给 UI 的任意列白昼辅助函数。`to_payload()` / `from_payload()` 处理可 JSON/MessagePack 的字符串键对象；`from_payload()` 对缺失、截断、类型错误、与 epoch/x/latitude 不一致、或极昼/极夜时 sunrise/sunset 不是 `None` 的数据返回 `None`，不会破坏正常视野。
- `World.view_snapshot` 与 `observation_snapshot` 在顶层加入 `solar`，用登记兴趣时同一个显式 `now`/默认 ecology 时钟、中心角色 x 和由中心角色 y 换算的纬度生成。纬度来自与本世界地形气候共享的 `LatitudeLayout`（`world.latitude_layout`，由种子树派生）：`latitude_degrees_at(y)` 以 `layout.center` 为赤道，`(center - y) * 90 / boundary_distances[3]`，y 越小（地图北面）越北为正，极地/遥远之地边界映射 ±90°，更远的遥远之地夹紧在 ±90°。其键恰好是 `epoch`、`x`、`latitudeDegrees`、`longitudeDegrees`、`longitudePeriodCells`、`dayLengthSeconds`（固定的一整个太阳日周期 1440 秒，不是昼长）、`phase`、`localHour`、`localClock`、`sunElevation`、`daylight`、`period`、`seasonAngleDegrees`、`declinationDegrees`、`dayLengthHours`、`sunriseLocalHour`、`sunsetLocalHour`。中心角色不存在时观察快照的 `solar` 为 `null`。`world_snapshot` 不加 `solar`；太阳时、纬度与季节本身不写任何存档字段。**当前 `SAVE_FORMAT` 为 7（结构层新增，见下），`API_VERSION` 仍为 5**。
- 客户端 `RemoteWorld.solar` 解析为 `SolarSnapshot | None`，缺失或非法 `solar` 的 mock/旧状态视为 `None` 且不影响其他状态；`fetch_map()` 仍返回原始 state。`RemoteWorld.solar_at(x)` / `daylight_at(x)` 可在最近一次快照的同一 epoch、同一纬度对任意 x 重采样。
- 桌面 UI 不等待世界 revision 或网络变化：`MainWindow` 顶栏紧凑 `solar_label` 芯片（例如 `太阳时 12:34 · 昼`；`暮` 为晨昏，`夜` 为夜）的提示说明经度、每宏观区域列 1 太阳时、24 分钟一昼夜、23.44° 黄赤交角、365.2422 游戏日一年，并动态显示当前位置的纬度、太阳赤纬与昼长；专用 0.5 秒计时器推动标签与重绘，关闭窗口时停止。主画布在绘制完地形/景物/角色等最上层按每个可见世界 x 的白昼计算 28 段水平半透明夜色渐变（低饱和冷蓝灰、峰值 alpha 128，白昼为 0，晨昏平滑）；所有列复用快照的同一纬度与季节，不是整张统一的全局开关。地图窗口在标记下方对地图矩形用同一规则着色，并在信息标签追加太阳时/时段、纬度与昼长；其计时器在关闭时停止。没有 `solar` 的假世界不显示芯片、不染色、不报错。本次只在已有画面上叠加夜色和太阳时，不改变现有地形/美术风格，不做整体美术重做。

## 服务端 API v6

普通世界、controller、命令和生态路由需要 `Authorization: Bearer <token>`；host token 来自会话文件，actor token 来自 `/api/controllers` 或账号登录。`/api/accounts/register`、`login`、`resume` 不需要 host token；`logout`、`heartbeat` 使用 controller token。账号角色不能用 host `/api/controllers` 抢占或 `reuse`。

**传输编码**：所有 HTTP API 的响应体，以及非空 POST 请求体，都是标准 **MessagePack** 二进制，`Content-Type: application/x-msgpack`（响应不带 charset）；没有 JSON fallback。空 POST 请求体视为空 map `{}`。非空请求体若缺少或带错 Content-Type 返回 `415 UNSUPPORTED_MEDIA_TYPE`；Media type 大小写不敏感并允许 `; params`。错误包仍是 `{ok:false,error:{code,message}}`，但同样用二进制发送。URL、查询串、`Authorization` 和 `X-Adventure-World` 头仍为文本；`session.json` 仍是 JSON，世界存档是二进制 `world.msgpack`。`adventure/wire.py` 提供零依赖的 `pack_wire`/`unpack_wire`：支持 `null`、bool、64 位整数、有限浮点、UTF-8 字符串、list 和字符串键 dict（完整边界见该模块文档）；非法类型、越界整数、非有限数、截断/尾随字节、非法 map key 或过深嵌套都会抛 `WireEncodeError`/`WireDecodeError`。

| 方法与路径 | 用途 |
|---|---|
| `GET /api/world` | 世界元数据和全部角色 |
| `GET /api/world/view?center=<actorId>&width=&height=` | 以指定角色为中心的视野、全部角色、可见的 `entities`/`creatures`/`structures`/`campfires`、最近可见 `chat`、该角色的 `inventory`、`body`、`resting` 和按请求派生的顶层 `solar` |
| `GET /api/world/observe?center=<actorId>&radius=&since=&waitMs=` | 紧凑观察、长轮询、可见的 `entities`/`creatures`/`structures`/`campfires`、最近可见 `chat`、该角色的 `inventory`、`body`、`resting` 和顶层 `solar`（无中心角色时为 `null`） |
| `GET /api/world/ecology` | 只读生态调试摘要（`EcologyManager.debug_summary()`；host/controller 均可，受世界头守卫）；不触发模拟、登记兴趣或写盘 |
| `POST /api/controllers` | 领取或创建角色，返回 controller token |
| `POST /api/controllers/release` | 释放 controller |
| `POST /api/accounts/register` | 首次注册账号（当前 join code + 昵称、密码、`kind`），返回 controller/resume token |
| `POST /api/accounts/login` | 昵称 + 密码登录并接管角色，返回新的 controller/resume token |
| `POST /api/accounts/resume` | 用持久 `resumeToken` 自动恢复；返回同一 token 和新的 controller |
| `POST /api/accounts/logout` | controller 登出：立即隐藏角色、撤销 controller 和 resumeToken |
| `POST /api/accounts/heartbeat` | controller 心跳；已隐藏的账号角色可在此恢复 |
| `POST /api/actors/<actorId>/commands` | 对 controller 自己的角色执行 `move` / `say` / `interact` / `inventory` / `inventory_move` / `use_item` / `rest` |
| `POST /api/shutdown` | 仅 host token 可用的本地停服 |

`POST /api/controllers` 的字段：`kind`（必填）、`actorId`、`reuse`、`name`、`spawnNearActorId`、`rename`、`force`。`actorId` 与 `reuse` 不能同时使用；`rename` 只能和 `actorId` 一起使用。controller 只能读取和命令自己的角色；host token 可以读取任意角色，但不能直接命令角色，也不能领取账号角色（显式 actorId 返回 `403 ACCOUNT_REQUIRED`，`reuse` 跳过账号角色）。

账号成功响应包含 `ok`、`token`、`controllerId`、`resumeToken`、`resumeRevision`、`actor`、`created`、`reclaimed`、`worldId`、`worldName`、`generator`、`seed`、`revision`、`apiVersion`。`register` 返回 201；`login`/`resume` 返回 200。`resumeRevision` 在 register（=1）、密码 login、logout 时递增；`resume` 成功不递增也不轮换 `resumeToken`（固定 token 多对话安全），但总会签发新 controller 并撤销旧 controller。下一次密码 login 才轮换 resumeToken。账号错误码：`403 INVALID_JOIN_CODE`、`409 ACCOUNT_EXISTS`、`401 INVALID_CREDENTIALS`、`401 INVALID_RESUME_TOKEN`、`403 ACCOUNT_REQUIRED`；隐藏账号的普通 controller 请求返回 `409 ACCOUNT_OFFLINE`，`heartbeat` 可恢复。请求字段缺失/未知为 `400 INVALID_REQUEST`。

会话文件包含 `apiVersion: 6`、`capabilities`、`host`、`port`、host token、`joinCode`（每次 server 启动随机，`--join-code` 可固定）、`presenceGraceSeconds`（默认 30，`--presence-grace-seconds` 可配置）、`controllerTtlSeconds`、`worldId`、`worldName`、`generator`、`seed` 等字段。`--host` 默认 `127.0.0.1`，也支持 `0.0.0.0` 绑定；session 写实际 host。世界快照和视野快照也带有 `generator`，客户端据此选择对应地形的显示定义。公开 `actors` 列表不包含隐藏账号角色；视野和观察快照顶层仍带中心角色的 `inventory`、`body`、`resting`，以及最近可见 `chat`、可见的 `entities`/`creatures`/`campfires` 列表和派生的 `solar`。

## 生存状态、病况与离线

- 每个角色（人类和 AI 相同）有一份 `BodyState`：可见五项 `hydration`、`nutrition`、`bodyTemperatureC`（°C）、`energy`、`morale`，外加隐藏的 `health`、`reserve`（长期营养储备）和 `sleepDebt`。`energy` 的语义是短期疲劳/精力，**不是卡路里，也没有注意力数值**。这些隐藏字段不在 view/observation 快照或插件 state 文本里。
- **饥饿是两层**：`nutrition` 是短期饱食（仍按 25/游戏日消耗）；隐藏 `reserve` 0–100 仅在饱食 <20 时按 3.5/日消耗、饱食 ≥70 时按 4/日回补，储备归零后才按 35/日累积饥饿 strain。健康成人有水的无食物时间线约 4–6 游戏周，而不是 6 天左右。旧 `nutrition<30` 直接伤健康的规则已删除；低精力本身也不再直接伤健康。
- **睡眠与休息**：`Ctrl+R` 发送 `{"action":"sleep","sleeping":true|false}`，可在任何地方睡眠，不必靠近火。每次睡眠至少持续 **4 游戏小时（4 现实分钟）**；未满前 `sleep:false` 和 `move` / `interact` / `use_item` / `rest` 都被拒绝，并提示还差多久。睡满后可再按 Ctrl+R 醒来，不会自动醒；之后普通动作会先唤醒再执行，`say` / `inventory` / `inventory_move` 不打断睡眠。睡眠与 `resting` 互斥。隐藏 `sleepDebt` 0–24 游戏小时：清醒 +0.5/h，睡眠按 `sleepQuality × 1.0` /小时偿还；高债务产生“困倦/昏昏欲睡”并降低精力恢复上限。**睡眠精力恢复**按 `30 × sleepQuality` /游戏小时（`SLEEP_ENERGY_RECOVERY_PER_HOUR=30`），不乘隐藏健康系数；质量 1 时约 4 游戏小时从 0 回满，雪地+火（质量 0.7）约 4.8 小时；精力仍受水分/饱食 ≥30、流感期和睡眠债修正。`sleepQuality` 由干湿、篝火和寒冷环境计算，顶层快照有 `sleeping`、`sleepQuality`、`sleepElapsed`、`sleepCanWake`。睡眠期间仍会饥饿、受冷和经历病程。
- **寒冷与口渴**：无火时核心体温按游戏小时下降（冷 0.12、雪额外 0.18、湿 0.32、湿地潮湿 0.05°C/h），篝火/温暖处按 +0.75°C/h 回升；35–32 / 32–28 / <28°C 为轻/中/重度低体温，<31°C 寒战停止、不能仅靠自身复温。河滩不再算湿身，湿地只是 damp；没有衣物系统。水分 <80 出现口渴、<60 口干、<30 脱水；体温 >37.5°C 时发热额外失水 `8×(体温−36.5)/日`。
- 病况只有 `flu`，显示名现在是**“流感”**：潜伏 1–4 日、急性症状 3–7 日；恢复期延长至发病后约 14 日（残留咳嗽/乏力），不是 1–3 日。症状含发热（约 70% 感染，按种子确定）、畏寒、乏力、食欲不振、咳嗽、咽痛、鼻塞流涕、肌肉酸痛、头痛；约 30% 为无典型发热的轻症路径。没有伤口/中毒或人际传播；寒冷/疲劳只提高易感，不写成直接产生病毒。
- `view_snapshot` / `observation_snapshot` 顶层 `body` 只有中心角色：`{needs:{hydration,nutrition,bodyTemperatureC,energy,morale}, conditions:[{key,name,phase}], symptoms:[string]}`，另有顶层 `sleeping`、`sleepQuality`、`sleepElapsed`（已睡游戏小时）和 `sleepCanWake`（睡满 4 小时后为 true）。`health`、`strain`、`reserve`、`sleepDebt`、`susceptibility`、`fluChecks` 只在服务端 `World.body_status` 和存档中。
- `World.tick(now)` 推进可见角色；未登录、被隐藏或没有活动 controller 的角色完全暂停，上线/显示后从原值继续、不追补离线时间。`World.apply_body_effect(actor_id, hydration=..., nutrition=..., morale=..., energy=..., temperature_delta=...)` 是物品和其他系统改变身体的公共入口（delta、自动 clamp、仅变化时保存）。
- 低 `health` 时同一移动命令的有效步数下降（最低仍为 1）、每步耗精力增加、恢复变慢；`health` 归零进入 `downed`，普通命令被拒绝并显示可读症状。暂不提供复活；`sleeping` 在 downed 时自动清除。
- **移动精力成本**：每个实际移动的格子消耗 `0.02 × (1 + 2×(1−health/100))` 精力（满健康 10 格约 0.2；低健康最多 3 倍），同时每格扣 0.04 水分、0.02 饱食。此成本不是热量换算，是游戏化的疲劳值。

## 物品栏、双手、采集与篝火

- **物品栏**：所有角色都有 `right_hand`（3 格）、`left_hand`（3 格）和 `backpack`（27 格），服务端权威。物品定义在 `adventure/inventory.py`：`flower_cluster`（花簇）、`raspberry`（树莓）和 `twig`（枯枝），每种最大堆叠 99（`MAX_STACK_SIZE`）。堆叠仍为 `{"item": "<id>", "count": n}` / `null`；`add` 依次填右手、左手、背包。
- **`interact` 命令**：`{"action": "interact"}` 继续先按角色当前格、邻格顺序采草莓/花簇；之后在树附近（相邻 8 格内第一棵可选树）拾 1 根枯枝，每棵树 120 秒冷却（持久化，不砍树）；最后在邻接 `river`/`stream`/`great_river` 淡水（不含海洋/湿地）喝水，hydration +12。返回 `result.collected` 或 `result.drink`，顶层返回更新后的 `inventory` 与 `body`。满背包不会消耗树莓/花/枯枝。
- **`use_item` 命令**：`{"action": "use_item", "hand": "left"|"right", "slot": 0..2}`。树莓：nutrition +8、hydration +4；花簇：morale +5；均消耗 1。枯枝：全物品栏至少有 3 根时消耗 3 根，并在相邻可走、无水、无角色/实体/结构/篝火的格子搭起 `campfire`（第一格按 N,E,S,W,NE,NW,SE,SW 顺序选择）；没有位置或不足时返回原因和不消耗。
- **篝火与 `rest`**：篝火持续 480 秒，阻挡移动，通过顶层 `campfires`（`{id,x,y,expiresAt}`）放到视野/观察快照；到期由 tick 删除。`{"action":"rest","resting":true}` 要求 2 格内有燃烧篝火；移动或成功使用物品会取消。`resting` 是快照顶层的当前角色 bool。火边会取消受寒/潮湿的降温惩罚，并提高精力/精神恢复；相关效果仍走身体 tick。
- **`inventory_move` 命令**：`{"action": "inventory_move", "from": "right_hand"|"left_hand"|"backpack", "fromIndex": int, "to": ..., "toIndex": int}`，容器数量分别 3/3/27，下标从 0 开始。移动/合并/交换规则与以前相同。
- **花簇**：草地（terrain id 0）有花变体是 variant 2（tile code 2），采集后本格变为无花草地 variant 1（code 1），并记录 `regrowsAt = 当前墙钟时间 + 60 秒`。到时后恢复为 variant 2。花簇只改变地块，不涉及实体；`World.tile_code`/view/observation 会立即看到变化，revision 递增并保存。
- **花丛再生 tick**：`World.tick_flower_regrowth(now=None)` 当 `now >= regrowsAt` 时恢复花并清除计时器，返回恢复的 `[(x, y), ...]`，**不启动线程**；`World.tick` 会通过已注册的监听器自动调用它。`World.set_tile_code(x, y, code)` 是安全修改单个 tile（校验、bump revision、保存）的服务端辅助方法；`World.add_inventory_item` / `World.inventory_can_accept` 供其他服务端系统和测试使用。
- **树莓 hook（已接入）**：`World.harvest_entity_at(actor_id, x, y)` 检查该格是否有成熟树莓丛以及物品栏是否能接收树莓；成功时摘取并返回成熟状态已更新的树莓丛 payload，否则返回 `None`。`interact` 按固定格子顺序调用它，并把返回物品放入角色物品栏；物品栏满时不会消耗树莓丛。
- **客户端操作**：底部两组手栏各 3 格；`1/2/3` 选右手格、`Ctrl+1/2/3` 选左手格（仅本地 UI 状态）；`F`/`Ctrl+F` 使用右手/左手物品；`E` 采集/拾枯枝/喝水；`R` 火边休息；`Ctrl+R` 睡眠/醒来（任意地点，至少 4 游戏小时，质量看环境）；`H` 开关身体详情；Tab/I 开关 27 格背包；M/C 地图/区块边界；Enter 聊天、F1 帮助、F3 生态调试。顶栏不再显示地图/区块边界按钮；H/F/R 等窗口级快捷键关闭自动重复，聊天/弹窗输入时不截获字符。

## 存档格式

当前只支持 **format 8** 的二进制世界存档 **`world.msgpack`**（世界目录下的标准文件名）。存档由 `adventure.wire.pack_wire` 写出、`unpack_wire` 读入，顶层是一个字符串键 map；不再写、也不再读 JSON 世界存档。**旧 format 7 及更早、旧 JSON、旧 `creatures` 顶层键、旧 ecology version、legacy foodWeb/旧 agent 字段迁移、缺省字段/top-level key fallback、旧 `terrain-v1` 迁移工具均已删除**；读档只接受当前 schema，缺失必需 key、旧版本、错误类型或损坏的 MessagePack 都抛 `SaveError`。

- 必需顶层键：`format`（=8）、`worldId`、`worldName`、`generator`、`seed`、`chunkSize`、`actors`、`chat`、`entities`、`structures`、`ecology`、`chunks`、`inventories`、`bodies`、`campfires`、`twig_cooldowns`、`resting`、`flower_regrowth`、`accounts`、`createdAt`、`updatedAt`。新存档总是全部写出；未知/缺失/损坏字段直接报错，不做兼容填充。
- `structures` 固定为 `{"version": 1, "populatedChunks": ["cx,cy", ...], "blocks": [{"kind", "x", "y", "variant"}, ...]}`；`populatedChunks` 是已处理区块（含没有落块的已掷骰区块），读档后这些区块不再重掷/重生成，已有块原样恢复。读档校验 version、chunk key、块字段（缺失/额外字段、未知 kind、越界 variant、重复格、非整数坐标都拒绝）；没有旧结构字段 fallback。
- `actors` 是角色列表（`actorId/kind/name/x/y/steps`）。`accounts` 为 `{"version":1,"accounts":[{"name","kind","actorId","passwordHash","resumeRevision","resumeTokenHash"}]}`；每账号绑定恰好一个角色，密码只存 PBKDF2-HMAC-SHA256 verifier，resumeToken 只存 SHA-256 hash。账号角色在所有读档/重启后初始 hidden，直到 login/resume/heartbeat。
- `chunks` 以 `"cx,cy"` 为键保存当前 `terrain-v2` 区块；`entities` 为 `{"populatedChunks":[...],"list":[...]}`；`ecology` 当前 `version=5`，每个 local/macro 区域必需 `x/y/forage/populations/updatedAt/migrationCooldown/homeLocal/foodWeb`（local 还必需 `agents`），顶层必需 `interest`（TTL/cap/sequence/evictions/records）；new region 不重抽 web，旧 ecology 不读取。
- `chat` 是最近至多 `CHAT_HISTORY_LIMIT=200` 条消息，每条必需公共字段和 `audience`（缺失 audience 不再 fallback）；`inventories` 必须为当前每个 actorId 提供完整 `right_hand` 3 + `left_hand` 3 + `backpack` 27（未知/缺失 actor 条目报错）；`bodies` 为每个 actorId 的 `needs/conditions/strain/susceptibility/fluChecks`（隐藏健康数据不进入公开快照）；`campfires` 为篝火列表，`twig_cooldowns` 是树实体 id → 世界时间，`resting` 是正在休息的 actorId 列表；`flower_regrowth` 是 `"x,y" -> 墙钟秒` map；`entities` 等均必需，不再有“缺 key 按空状态”分支。
- `World.save()` 写临时文件后原子替换 `world.msgpack`；读写在失败时抛 `SaveError`。`WorldCatalog`、launcher、CLI 与测试统一使用 `world.msgpack`。旧存档请直接删除，不做迁移；主工作区的旧存档文件由维护者清理。

## 运行

```powershell
python -m adventure
```

选择一个世界并点击“启动世界”。要测试本机多人，在运行状态下点击“添加玩家”；可以在名字对话框中输入新角色名称。

其他方式：

```powershell
# 单独运行服务端
python -m adventure.server --save saves\worlds\<目录>\world.msgpack

# 手动打开一个额外客户端；名字只在新建角色时使用
python -m adventure.client --name Alice

# 打开同一世界的第二个窗口（领取空闲人类角色，没有时新建）
python -m adventure.client
```

规则：

- 管理界面一次只运行一个世界。
- 关闭所有客户端后，管理界面会停止该世界的服务端；点击“停止世界”会立即停止所有客户端和服务端。
- 客户端窗口领取第一个空闲的人类角色；没有空闲角色时创建一个新角色。角色在客户端退出后仍保存在世界里，controller 被释放，下次客户端可以重新领取它。
- 管理界面启动的本地服务端监听 `0.0.0.0` 供局域网加入，并显示局域网地址、端口与加入码；其他设备连不上时请允许 Windows 防火墙通过该 TCP 端口。客户端通过地址和账号 controller token 访问远程世界，不使用远程服务器的 host token。直接运行 `python -m adventure.server` 时 `--host` 仍默认 `127.0.0.1`。
- 世界名称最多 48 个字符；角色名称最多 24 个字符。
- 新世界的初始人类角色由 `find_initial_walkable` 生成：优先在原点附近寻找可走格；原点为海洋或附近找不到时，探测附近大陆板块中心。此后新建角色只会在锚点角色附近的可走且未占用格生成。

依赖：Python 3.13 + PySide6（Qt 6.9.1）。世界核心、HTTP API、进程管理、存档和管理界面只使用标准库 + PySide6。

## 让 AI 加入

1. 启动世界。
2. 在 DSH 对话里让 AI 用账号昵称和密码登录；第一次注册新账号时还需要管理器显示的 join code。
3. AI 调用 `adventure_login`。带 `joinCode` 时注册账号并创建该账号在本世界唯一的 AI 角色；已有账号省略 `joinCode`。插件只保存返回的 `resumeToken`，不保存密码，并绑定本对话的 `{agentId → worldId, actorId}`。
4. 之后 AI 可以调用 `adventure_get_state`、`adventure_move`、`adventure_say`、`adventure_interact`、`adventure_inventory`、`adventure_use_item`、`adventure_rest`、`adventure_events`、`adventure_event_policy`。显式退出用 `adventure_logout`：角色立即隐藏，controller 和 resume token 被撤销，本地凭据删除，存档中的角色状态保留。
5. 关闭并重新启动同一个世界时，保存的账号凭据和角色 ID 不变，新 DSH 对话会自动恢复同一角色并接管 controller。旧对话不会在失败后自动抢回 controller；需要显式 `adventure_login`。启动另一个世界时，旧世界的凭据会被拒绝，不会自动创建新角色；需要在新世界重新 `adventure_login`。
6. 只有 subagent tree 的顶层对话能使用账号；委派子智能体不会自动恢复或接管。关闭对话或停止插件会停止心跳，角色在约 30 秒宽限期后隐藏，状态仍保留。

| 工具 | 作用 |
|---|---|
| `adventure_login` | 用 `name` + `password` 登录；首次注册时再传 `joinCode`。每个账号在每个世界只有一个角色，不存在直接创建角色的 `adventure_join`。 |
| `adventure_logout` | 立即隐藏当前账号角色，撤销 controller 和 resume token，并删除插件保存的凭据。 |
| `adventure_get_state` | 读取自己的角色、所有其他角色、局部地图、五项身体数值、病况/症状和休息状态。不包含隐藏健康。 |
| `adventure_move` | 移动自己的角色；可重复步数，遇到地形或任何其他角色提前停止。 |
| `adventure_say` | 让自己的角色在窗口中说话。 |
| `adventure_interact` | 采集花簇/树莓、在树旁拾枯枝或在淡水旁喝水，返回结果、物品栏和身体摘要；与人类按 E 使用同一服务端命令。 |
| `adventure_inventory` | 查看右手 3 格、左手 3 格和 27 格背包；传入 `from`/`fromSlot`/`to`/`toSlot`（槽位从 1 开始，容器为 `right_hand`/`left_hand`/`backpack`）可移动整堆、合并或交换。 |
| `adventure_use_item` | 使用指定手（`left` / `right`）的 1–3 号格：吃树莓、闻花簇或消耗 3 根枯枝在相邻空地搭篝火。 |
| `adventure_rest` | 在燃烧篝火 2 格内开始/停止休息；省略 `resting` 时按当前状态切换。 |
| `adventure_events` | 查询持久语义事件日志（含低等级/重复记录）并覆写单条等级。 |
| `adventure_event_policy` | 读取或修改**当前角色**的事件规则。 |

自动事件在角色周围 5×5 内生成，类型统一为 `actor_entered`、`actor_left`、`actor_moved`、`terrain_changed`；事件带其他角色的名称、`actorId` 和类型。固定 `follow` 动作会追赶触发事件的角色，地形事件则追赶最近的其他角色。事件规则按 `{worldId, actorId}` 保存，不同 AI 的策略互不覆盖。

## 桌面客户端

- 方向键或 WASD 移动自己的人类角色，按住可连续移动，同时按住两个方向可斜向移动；镜头跟随自己的角色。长按时的移动按行走动画节拍调度，不依赖系统的按键自动重复。
- 底部为右手 3 格（`1·2·3` / `F` 使用）和左手 3 格（`Ctrl+1·2·3` / `Ctrl+F` 使用）两组手栏，Tab/I 打开/关闭 27 格背包；点击手栏格选择该手当前格，点击背包格移动/合并/交换；悬停显示物品名和数量。
- H 开关左上角身体面板：收起时一行症状文字，展开显示水分、饱食、体温、精力、精神五项数值和病况/休息状态；睡眠时显示“睡眠中 · 质量 好/一般/差 · 已睡 X/4.0 游戏小时”，睡满后“已睡满，可按 Ctrl+R 醒来”。隐藏健康、营养储备和睡眠债永远不显示。E 同时处理树旁枯枝与邻接淡水；R 在火边休息/取消，Ctrl+R 睡眠/醒来（至少 4 游戏小时）；顶栏地图和区块边界按钮已移除，M/C 仍可用。
- 正式客户端使用后台网络线程：移动先以最多 3 步的本地预测立即显示，服务端确认后校正；视野每约 0.5 秒同步一次（最多一个在途请求），不再每次移动请求整张视野，也不会在预测窗口满时继续发命令。`interact` / `inventory_move` / `inventory` 通过同一 worker 队列的通用命令通路异步执行，结果返回后合并服务端权威 `inventory`，不阻塞界面。
- 暂时等不到服务端时界面仍可操作；请求超时或短暂断连会重试并重新同步当前位置，不会直接关闭客户端。状态显示在顶部状态栏中。
- 画面会绘制所有其他人类和 AI 角色，并显示名字、说话气泡和屏幕边缘标记；同时按地形、树莓丛、树、地面生物、角色、鸟的层次绘制树莓丛、树、兔子、鸟和狐狸，带树冠摇摆、树莓晃动、兔子跳跃、鸟振翅和狐狸巡游/摆尾动画。
- 主画布在地形之后绘制结构后层的荒原残垣，再绘制景物/实体/生物/角色：`wall`/`pillar` 是带阴影与砖缝/柱身的阻挡石块（残墙 3 变体、石柱 2 变体），`floor`/`rubble` 是低矮可走的石板（4 变体）和散落碎石（4 变体）。结构块只来自 `structures` 列表，不会作为实体重复绘制；没有结构数据的旧状态或假世界不绘制、不报错。地图窗口用较淡的结构标记和图例显示它们，信息栏包含 `结构 N`。
- 昼夜按经度、纬度和季节变化：主画布覆盖随世界列采样的夜色渐变，顶栏 `solar_label` 显示当前本地 `太阳时 HH:MM · 昼/暮/夜`（专用计时器刷新，不依赖 revision/网络；关闭停表），提示和本地地图信息包含纬度、赤纬/昼长；本地地图显示同样染色和太阳时信息。没有 solar 的假世界保持原画面且不显示芯片。
- 被其他角色挡住时会显示对方名字；人类和 AI 都不能进入任何其他角色所在格。
- F3 打开/关闭只读“生态调试”浮层：默认完全隐藏，仅打开时约每秒通过 `GET /api/world/ecology` 获取摘要，关闭即停；不抢焦点、不阻塞输入，失败显示可读错误。浮层显示 version、local/macro 区域、active/inactive、offline pending/catchups/steps/births/deaths/predation、interest records/sequence/evictions、migration 数。
- 客户端只使用 `RemoteWorld`/`ClientSession`：通过 controller token 请求 `view` 和命令接口，不直接读写存档。客户端关闭时会释放 controller 并停止后台线程。
- 客户端不负责启动/停止服务端，也不负责保存世界；这些都由管理界面和服务端完成。

## 打包

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build-adventure-exe.ps1 -Msix
```

产物为 `dist\YamAdventure.exe`，以及可选的 `dist\msix` 布局。单文件版本包含管理器/服务端/客户端三个模式；冻结版本的数据目录改为 Windows `Documents\YamAdventure\saves\`，可用 `YAM_ADVENTURE_DATA_DIR` / `YAM_ADVENTURE_SESSION_FILE` 覆盖。MSIX 清单和说明见 [packaging/msix/README.md](../packaging/msix/README.md)。

## 测试与验证

```powershell
.\scripts\test-adventure.ps1          # Python
.\scripts\test-adventure-plugin.ps1   # Node 插件
```

`.\scripts\test-adventure.ps1` 同时运行 Python 中央测试和地形测试，`.\scripts\test-adventure-plugin.ps1` 运行 Node 插件测试。UI 测试使用 `QT_QPA_PLATFORM=offscreen`，并通过真实的 `RemoteWorld` → HTTP → `World` 路径运行。

## 当前限制

- 管理界面“启动世界”会绑定 `0.0.0.0` 以便局域网加入，不提供公网穿透或自动端口映射；跨公网需自行转发端口并自行承担暴露风险。直接运行服务端时仍默认只监听本机。
- 桌面界面已接入账号登录、注册、恢复和“退出角色”。登录/注册成功后只在本机保存服务器地址、昵称与 `resumeToken`（不保存密码），明确退出会清除已保存的 `resumeToken`。正常关闭客户端窗口只会停止心跳/释放 controller，角色在在线宽限期（默认 30 秒）后隐藏，不会吊销账号凭据；需要立即退出账号时请点击顶栏“退出角色”。本地 host-token 人类角色不显示该按钮。
- 一个 controller 只控制一个角色；一个角色同时只属于一个 controller。controller 是运行时的；host token 不能领取账号角色。
- 多个客户端同时运行时，关闭所有客户端会停止服务端；如果只想保留服务端，请直接运行 `python -m adventure.server`。
- 没有战斗、通用寻路、丢弃物品、花簇之外的物品合成或制作配方书；可用的自然制作只有枯枝搭篝火。身体只有流感、没有伤口/中毒/人际传播，健康归零为 `downed` 且没有复活；睡眠没有单独的完整临床模型，`energy` 不是卡路里，也不实现注意力。采集目前支持花簇、树莓、树旁枯枝和邻接淡水，地形变化只限花丛采集、再生与结构物化后的结构格花丛清理。固定 `follow` 是一个事件处理动作。结构目前是 chunk-local 的静态残垣（`ruined_foundation`），没有跨区块结构或运行时建造/拆除；桌面 UI 已能绘制现有残垣的静态结构块（当前贴图是代码生成的程序化外观）。
- 旧版 API（`/api/state`、`/api/observe`、`/api/join`、`/api/move`、`/api/say`）、旧版世界存档和 `empty-v1` generator 不在运行时兼容；`terrain-v1` 迁移工具已删除。旧版插件事件策略（v2/v3）也不再迁移，读取时按无效处理并使用当前 v4 默认策略。`adventure-plugin` 只支持 API v6；旧 v5 会话会被拒绝。
