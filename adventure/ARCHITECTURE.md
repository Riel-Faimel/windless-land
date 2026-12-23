# 代码组织：通用角色、控制者与进程边界

这份文档说明 `adventure/` 的对象划分和进程边界。目标是让世界状态、角色规则、控制权、持久化、网络传输和进程生命周期各有明确归属，不保留历史协议或旧存档的兼容分支。

## 七条规则

1. **管理者用组合。** 管理者持有其他管理者或子进程。
2. **角色是通用对象。** 角色用稳定的 `actorId` 寻址；`kind` 只是 `human` / `ai` 描述性元数据，移动、碰撞、说话和生成走同一套操作。世界没有 `primaryActor` 之类的特殊角色。
3. **控制权是独立的运行时资源。** 人类客户端和 AI 智能体都通过 controller 获得 actor token；服务端按 controller 授权，不靠“这个角色是人类还是 AI”判断权限。
4. **只有服务端写世界。** 客户端和插件只通过 HTTP 命令改变世界；管理界面只发现存档和调度进程。
5. **身份跟着世界，不跟着服务端进程。** 存档有稳定的 `worldId`；每个 AI 绑定到 `{worldId, actorId}`。同一世界重启可以续接，换世界必须重新 join。
6. **地形模块只声明生境与变体，字段和裁决在生成器。** 模块不直接写区块；生成器按纯字段计算候选并逐格仲裁，再让胜出模块决定该地形的变体。
7. **结构后层独立于地形。** 地形按原流程先生成；之后独立的 `StructureManager` 才按种子逐区块掷骰并放置结构块。结构模块只读最终地形/字段/占用格，不修改 terrain，不参与地形候选与仲裁；首版严格 chunk-local。结构物化后、实体生成前，`World` 仅清除结构格上的花丛变体（grass variant 2 → 既有无花 variant 1）与 `_flower_regrowth` 计时器（格状态更新；地形生成、规则和布局不变）。

## 结构

```text
World (manager)
├── ChunkManager ── owns ── Chunk
│    └── composes ── ChunkGenerator
│         ├── WorldModel: SeedTree -> PlateField -> ElevationField -> ClimateField/HydrologyField
│         │              SeedTree -> LatitudeLayout -> ClimateField
│         ├── GeneratorSpec + TerrainRegistry
│         └── TerrainModule: grass, river, wetland, stream, great_river, ocean
├── StructureManager ── owns ── StructureBlock cache (by cell), populated chunks
│    └── StructureRegistry ── StructureModule (ruined_foundation) + block palette
│                               reads finalized terrain keys/field samples + occupied cells
├── EntityManager ── owns ── EntityRegistry modules (tree/raspberry_bush/rock/stump),
│    │                          lazy per-chunk placement, generic blocking/harvest/regrow
├── EcologyManager ── owns ── regional ecology (local 256 / macro 1024), sampled FoodWeb,
│    │                          forage fields, carrying-capacity populations, active-interest TTL/cap
│    └── per-region CreatureAgentPool ── owns ── rabbits/foxes/birds (P5 life histories; birds P7 flock/state)
├── ActorManager ── owns ── Actor (human / ai)
│    └── composes ── terrain probe (ChunkManager + blocking structures + blocking entities)
├── InventoryStore ── owns ── Inventory (right_hand 3 + left_hand 3 + backpack 27, per actorId)
├── BodyStore ── owns ── per-actor needs, hidden health/strain/reserve/sleep debt, flu conditions, sleep (offline paused)
└── Campfire / twig-cooldown / resting world state (item-use slice)

ControllerManager ── runtime actor claims + tokens
server process: World + WorldSimulation (thread: World.tick + periodic save) + GameApiServer
GameApiServer
├── host token: controller claims, world reads, shutdown
├── controller routes: actor view/observe/commands
├── /api/world/*
└── Session file

WorldCatalog (manager) ── owns ── WorldSummary
WorldListWindow ── WorldCatalog + LocalGameSession
LocalGameSession ├── server process: World + GameApiServer
                  └── N client processes: RemoteWorld + PySide6 UI
RemoteWorld ── controller token ── commands/view
AI plugin ── host reads + per-agent controller tokens ── commands/observe
```

## 被管理者和管理者

- `Chunk` 实现 `ManagedObject`，只保存非负整数 tile；tile 是否属于当前 generator 由 `TerrainRegistry` 校验。
- `ChunkManager` 持有 `ChunkGenerator`，负责按种子懒惰生成区块、补齐矩形、返回可走性探测，以及在无角色的新世界中寻找最近的可行走生成点。
- **结构后层**（`adventure/structures/`）：`StructureBlockSpec(key,name,variants,blocking)` + 默认小调色板（wall/pillar 阻挡，floor/rubble 可走）；`StructureSpec(key,name,seed_label,chance,block_kinds)`；`StructureModule` Protocol 只要求 `.spec` 和 `generate(ctx) -> sequence[BlockPlacement]`（纯粹确定、可返回空）；`StructureContext` 提供 chunk 坐标/16×16 最终 `terrain_key` 查询、world 坐标转换、`field_sample`、`unit`、chunk-local `occupied` 和 `place`；`StructureRegistry` 校验唯一模块/块 key、spec 类型、可调用 generate 和引用块是否存在；`StructureManager` 按注册顺序用 `SeedTree.unit(seed_label + "/chunk", cx, cy) < chance` 掷骰，校验 in-bounds/唯一/已知块/合法 variant/不与 actor 或先前模块重叠后原子物化缓存，`populate_chunk` 每 chunk 仅处理一次并返回是否新处理。默认模块 `ruined_foundation`（荒原残垣）是 9×7 残破柱廊/石基（完整柱廊背墙 + decay 侧/前墙 + 3 格门洞 + 核心可走石板 + 碎石），只落在 `grass`/`wetland` 地形；频率常量 `RUINED_FOUNDATION_CHANCE=0.06`。`World` 在 `ChunkManager` 之后构造独立 `StructureManager`（`world.structure_manager`/`structure_registry`/`structures` 只读；`World(structure_registry=...)` 可注入），`_populate_chunk` 先结构后实体，结构物化后、实体生成前清除结构格上的花丛变体（grass variant 2 → 既有无花 variant 1）及该格 `_flower_regrowth` 计时器（每次 pop 都幂等执行，含读档载入的既有结构格；只更新这些格的状态，不改地形生成/规则/布局），实体占用集合包含全部结构格，`_probe_surface`/`_probe_creature_surface` 同时检查 blocking 结构；`structures_at`/`blocking_structure_at` 为只读 helper。详见 [`structures/README.md`](structures/README.md)。**首版限制：模块只能写当前 16×16 chunk；没有跨区块结构或运行时拆除。** 客户端/UI 已接入静态块绘制（见下方“桌面 UI”与 `ui.py`）：`GameCanvas` 在地形层按 `world.structures` 和相机偏移绘制四种块，贴图来自 `adventure/sprites.py` 加载的 `adventure/assets/structures/<kind>_<variant>.png`（当前为临时占位 PNG），M 键地图用低层紧凑标记显示；UI 只导入 palette 的 kind/count，不导入结构生成逻辑。
- `Actor` 实现 `ManagedObject`，是所有角色的唯一类型：`actorId`、`kind`、`name`、`x`、`y`、`steps`。`to_dict()` 写 `actorId`/`kind`/`name`/`x`/`y`/`steps`。
- `ActorManager` 拥有角色映射和运行时说话状态。`move(actor_id, dx, dy, steps)` 对任何角色执行相同的碰撞/地形规则，并返回 `MoveOutcome(actor, moved, blocked, generated)`；`blocked` 是结构化的 `BlockedBy(actor|terrain, actorId, name)`。
- `World` 还拥有 `adventure/chat.py` 的有界 `ChatLog`：`say` 成功并保留 speech bubble 时，以发送时角色 `name/kind/x/y` 快照和 Chebyshev 距离 `CHAT_RADIUS=7`（15×15 格）内的 `audience`（含说话者）追加一条 `ChatMessage`；消息 `id` 每世界递增，历史上限 `CHAT_HISTORY_LIMIT=200`（丢最旧）。`audience` 随存档保存但不出现在对外快照；`view`/`observation` 的顶层 `chat` 只返回该中心角色可见的最近 `CHAT_SNAPSHOT_LIMIT=50` 条公共字段（时间/id 正序），`World.chat` 返回只读 `ChatMessage` 元组。`chat` 是 format 7 的必需顶层键并用 `audience` 持久化。
- `ActorManager.spawn(kind, name, actor_id?, anchor_actor_id?)` 在锚点角色（默认第一个角色）附近寻找未占用且可走的格子；不覆盖已有角色。`World` 传入的探测函数同时检查地形、blocking 结构块和 blocking 实体，所以新角色不会生成在树/墙/柱格上。
- `entities.py` 是 P3 模块化实体层：`EntitySpec` 声明 key/名称/变体数/地形/密度/阻挡/可采集/再生/生态角色；`EntityModule` 协议只要求 `.spec`，`EntityRegistry` 校验唯一 key、模块 spec 类型及关联 `EcologyRegistry` 中同 key 物种的角色/behavior/entity 表示（并拒绝带 ForageTraits/PopulationTraits 的实体 species）。默认模块顺序为 tree、raspberry_bush、rock、stump；tree/bush 保持旧密度、seed labels、ID 计数；rock 为 grass/wetland 密度 0.008、4 变体，stump 为 grass/wetland 密度 0.005、3 变体，二者阻挡、不可采、无再生。`Entity` 有 `id`、`kind`、`x`、`y`、`variant`，可采集/可再生的实体另有 `mature`/`regrowAt`；`EntityManager.populate_chunk` 逐格按 registry 顺序放置，`blocking_at`/`harvest_at`/`regrow` 全由 spec 分派（没有按 kind 的实体分支）。`World(entity_registry=...)` 可注入自定义注册表，`World.entity_registry` 只读。
- P3 区块：已存在 `entities.populatedChunks` 的区块保留已保存的 list（不补放 rock/stump）；新生成区块按当前 seed label、密度和四类模块生成，`entities` 是新存档必需顶层键。`DEFAULT_ECOLOGY_REGISTRY` 新增 tree/raspberry_bush（producer/entity，`sessile_producer`）和 rock/stump（structure/entity，`structure`），它们没有 P2 traits、不进入 P4b 尺度物种池或默认 food web；`scale_species_keys` 保持 local=`bird/grass/rabbit/seeds_insects`、macro=`fox/grass/rabbit`。
- P2 的 `EcologyManager`（`ecology/manager.py`）为 local（256×256）和 macro（1024×1024）区域保存确定性区域状态：保存的 `FoodWeb`、forage 场（`ForageField`，有限 `G_max`、P0 公式再生、`consume` 接口）、区域人口单位（兔/狐/鸟均为存活个体数；鸟由 1–3 对目标播种为 2–6 只小群）和区域拥有的个体 `CreatureAgentPool`。P4b 在新区域创建时按尺度物种池（由 `PopulationTraits.region_scale / forage_species / prey_species` 与食物声明闭包得到）调用 `sample_food_web`；只有 web 中的 producer 建 forage 场，只有 web 中的 consumer 才有人口目标/个体，承载量还要求 PopulationTraits 指明的食物边真实存在于 web（狐必须有兔生产量）。草场用 `ForageTraits`/`PopulationTraits` 数据驱动，默认物种/行为来自 `DEFAULT_ECOLOGY_REGISTRY`；已有区域的 web 从存档读取，激活/tick/重载不重抽，新物种注册只影响未来区域；P5 的个体取食复用这些 ForageField/FoodWeb。区域资源/habitat 估计只用稀疏确定性高程采样，不生成整区区块也不逐格扫描；P8 起 `updatedAt` 写入已模拟的 region，活跃兴趣 records/TTL/cap/sequence 也写入存档；当前 ecology payload 版本为 5。
- P4b 的 `RegionHabitat` 由稀疏样本近似：elevation/slope 为样本均值，temperature 直接取 field_model 的 `ClimateField.temperature(区域中心)`（因此使用同一套种子派生纬度布局和高程递减），humidity/flow 为陆地比例粗代理，wind 为 0；地形近似为 grass/wetland（有陆地）与 ocean（非全陆）。默认物种的 grass/wetland `HabitatRule` 被覆盖；依赖水文专属地形（river/stream/great_river）或精确气候字段的自定义物种只能近似过滤。`ecology.version` 当前为 5；区域创建时抽样并持久化 `FoodWeb`，读档不重抽，旧版本 payload 直接拒绝。
- **P5 个体生命史**由 `LifeHistoryTraits`（traits.py）、纯遗传函数（lifecycle.py）和 `EcologyManager._simulate_life` 组成，挂到默认 rabbit/fox；**P7 起 bird 也有 `LifeHistoryTraits`，不再是 P2/P7 proxy**。`Creature` 可选字段 `species_key/energy/age/genes/next_reproduce_at/next_feed_at/last_update_at` 与原有 view 字段并存；`energy is None` 仅作其他非生命史代理的兼容标识。活跃 local 区域 tick 顺序：forage 再生 → 现有确定性移动代理 → 中央生命史（先草食者后捕食者：maintenance+activity 扣能、真实取食/捕食、年龄；再按两亲本条件繁殖、扣能量；最后同步 `populations`）。草食者消耗 `ForageField.biomass`，捕食者杀死/移除同区域真实猎物并按 victim 实际 energy×同化效率获得能量；每类食物都要求已保存 FoodWeb link。默认兔/狐 `EnergySpec`/`ReproductionSpec`/`GeneSpec` 已启用；基因 `activity` 调制活动耗能与取食/觅食强度，`foraging`/`hunting` 调制同化效率，P6 即可做选择实验。
- P5/P6 默认参数：兔同化 0.05、繁殖成本 5 GEU、**P6 校准为 8 日龄成熟、10 日 interval、3 胎**；狐个体同化 0.8（真实猎物能量）、繁殖成本 20 GEU、30 日龄成熟、60 日 interval、2 胎、**取食间隔 0.75 日、饥饿阈值 0.3×max_reserve、`metabolic_scale=2.5/23`**；兔/狐初始能量 0.65×max_reserve、初始年龄 0.5–0.9×min_age，后代能量 0.4×max_reserve。`metabolic_scale` 只缩放个体维持+活动耗能，P1 EnergySpec/P2 capacity declarations 不变；`RABBIT_TURNOVER_RATE=0.35/day` 仅保留为 P2 初始承载量/target 校准，不是 P5/P6 出生率。生态 `populations` 对兔/狐/鸟都是存活个体数（`to_payload` 前同步）；P5/P6 鸟代理历史已由 P7 个体替换。macro 狐投影到 `homeLocal`，死亡/出生同步 macro `populations`，不按旧 target 补位；P8 起可在同一 macro 内真实迁移。
- **P6 行为选择**：`LifeHistoryTraits.gene_effect_floor/span` 数据驱动地把基因 0..1 映射到表型系数（默认 floor .5/span 1.0，即 0.5..1.5；span=0 作无选择对照）；`activity` 缩放耗能、草采食上限与捕食频率，`foraging`/`hunting` 缩放同化效率。默认变异率保持 0.02/0.04。P6 测试用 60 头合成草食者在 8000 GEU 草场进行 30 日真实多代模拟：3 个种子的有利 `foraging` 均值 0.550–0.558、高值频率 0.574–0.581（初值 0.5），同种子 `gene_effect_span=0` 对照仅 0.489–0.531 / 0.485–0.545，同种群中性 locus 0.425–0.504；6 头小种群在 20 日后仅余 4–5 头且均值 0.15–0.29，显示漂变/奠基者主导，不伪造收敛。默认 16 local 活跃、3 个代表种子 120 日 daily tick 校准后：performance 狐存活到 120 日，api-test 狐存活 30 日以上、约 60 日前因宿主本地兔量下降而灭绝，first 初始无狐且不补位；兔群在 44–257 只间稀疏波动（资源耗尽会降为 0，不 target 补位）。P6 无新持久化字段（当时仍为 3）；P7 增加鸟的持久化字段并升到 `ecology.version=4`。P8 再增加 `updatedAt`/`migrationCooldown`/`interest` 并升到 5。
- **P7 鸟群**：`FlockTraits`（`neighborhood_radius/separation_radius/separation_weight/alignment_weight/cohesion_weight/wander_weight/home_radius/home_weight`、飞行/取食/停栖 activity fraction、hunger/satiety、perch/flight durations、`max_group_size=6`）挂在 bird 的 `_SpeciesModule.flock`。`EcologyManager._simulate_flock` 在活跃 local tick 中以能量/计时切换 `perched/flying/foraging`；飞行/取食时按同种同区邻居做真实分离、对齐、凝聚、归巢与确定性游荡（`CreatureAgentPool.advance(skip_ids=birds)` 跳过旧游荡），并按 `MovementTraits` cadence 前进一格；可跨地形，perch/home 由 land estimator 取陆地点。鸟只吃 `seeds_insects` ForageField（必须有 web link），不参与兔/狐链、不被狐作为猎物；`_simulate_life` 对鸟只在 `foraging` 状态同化真实 forage，飞行/取食/停栖使用不同 activity fraction，能量≤0 死亡且无 target 补位。鸟繁殖沿用 P5 两亲本真实能量/年龄/间隔/基因机制（默认 5 日龄、10 日 interval、2 胎、成本 10 GEU），`max_group_size` 只截断超出 6 只的出生而不补位。P7 新增持久化字段 `Creature.flock_id/home_x/home_y/perch_x/perch_y/behavior_state/state_until`（payload 为 `flockId/homeX/homeY/perchX/perchY/state/stateUntil`；兔/狐保持未设置，payload 形状不变）；当前格式 round-trip 保留全部生命史/flock 字段，不重抽也不迁移旧鸟。`SEEDS_INSECT` 场由 P4b 食物网决定并照常再生。
- `Creature` 有 `id`、`kind`（`rabbit`/`bird`/`fox`）、`x`、`y`、`variant`、`facing`、`nextMoveAt`、`sequence`；P7 鸟另有 `flockId/homeX/homeY/perchX/perchY/state/stateUntil`。`CreatureAgentPool.advance(now, probe, skip_ids=...)` 用 seed tree + 稳定 ID + `sequence` 做确定性游荡，移动参数来自 `MovementTraits`（数据驱动）；P7 鸟由 `_simulate_flock` 中央 boids 调度（池跳过其游荡），地面代理在已生成区块使用真实地形/树检查，在未生成区块只用纯高程陆地代理，tick 不会生成新区块；鸟忽略地形；生物不阻挡角色。
- 活跃兴趣：`InterestTracker` 记录 view/observe 矩形覆盖的 local 区域，TTL 默认 60 秒、默认上限 16 个活跃区；多个请求取并集，过期删除，超限按 `(last_at, sequence, x, y)` 淘汰最旧项。P8 将 records + TTL/cap/sequence/evictions 写入必需的 `ecology.interest` 并在 load 时按当前 clock prune。`clear_interest()` 可清空。`World.view_snapshot` / `observation_snapshot` 在锁定状态下登记兴趣；显式 `now` 或注入 `ecology_clock` 可完全控制 TTL 测试。
- **P8 离线粗推进/迁移**：非活跃 local 采用 lazy catch-up（不逐 tick 全图、不把活跃模拟换个壳）：在区域重新激活或 macro 迁移探测时按 `updatedAt` gap 一次更新——forage 整段 `regrow`；存活 agents 按 rest activity 闭合代谢、按真实 ForageField/同化取食、有限捕食真实 prey；合格两亲本每位至多一胎；`offline_agent_budget=128`、`offline_max_births_per_region=16`、`offline_max_predation_kills_per_region=8` 是有界工作。保留 agent ID/genes，不重抽、不按 target 赋值；灭绝保持0；只有 `_seen_active` 历史且当前 schema 有 timestamp 的 region 才粗推进；gap≤0 不动。`EcologyManager._consider_predator_migration` 在活跃 macro 关系中检查：同一 macro 16 local、距离/坐标序，目标必须有真实 `prey_species`（默认 rabbit）且承载量>0、无其他 fox；目标缺状态时按需生成但不重抽已有 web；移动原 fox 个体并同步旧/新 local 与 macro `homeLocal/populations`；`migrationCooldown`（默认 1800s，持久化）避免每 tick 传送，无候选则留在原地按 P5 死亡；不把鸟当 prey。`EcologyTickOutcome`/`World.tick` 增加 offline 与 migration 计数；`EcologyManager.debug_summary()` 只读汇总 active/inactive、offline、migration、interest。`ECOLOGY_VERSION=5`，`SAVE_FORMAT=7`。
- `World` 组合地形、结构后层、实体、区域生态、角色和物品栏，处理锁、revision、保存和新 API 快照。新世界通过 `ChunkManager.find_initial_walkable` 放置初始人类角色：优先在原点附近寻找可走格，原点为海洋或附近找不到时探测附近大陆板块中心；`World` 不保存“主角色”状态，也没有 `human`、`companion` 或 `move_player` 分支。
- `World.apply_command(actor_id, command)` 是唯一写角色状态的入口，当前支持 `move`、`say`、`interact`、`inventory`（只读）和 `inventory_move`。成功的 `say` 会创建聊天消息并保存世界；其余命令返回结构化的结果、生成区块数和 revision；保存与 revision 更新在锁内完成。
- `inventory.py` 的 `Inventory` 是固定 9+27 格、可堆叠（默认上限 99）的纯数据对象；`InventoryStore` 按 `actorId` 懒创建空物品栏，并负责校验/序列化可选存档键 `inventories`。`interact` 在当前格和 8 个邻格（固定顺序）中每格先调用 `World.harvest_entity_at(actor_id, x, y)`（物品栏放不下树莓时不摘取），再检查有花草地（grass variant 2 → variant 1）；`World.tick_flower_regrowth(now=None)` 按持久化墙钟时间恢复花簇，不自己启动线程。
- `World.tick(now)` 显式推进树莓再生、**活跃** local 区域的 forage/生物游荡和已注册的 tick 监听器，并更新 revision 和未保存标记；非活跃区冻结。花丛再生已经通过 `World.add_tick_listener(callback)` 注册为监听器，与实体/生物共用这同一个循环。真实服务端的 `WorldSimulation`（`simulation.py`）在后台线程按间隔调用 `World.tick` 并按保存间隔统一写盘，停服时最终保存；`World` 和 `GameApiServer` 本身不启动该线程。花丛恢复时它现有的保存路径会立即写盘，其他 tick 变化由模拟线程按间隔保存。纯 forage 变化不会 bump revision（它不在生物投影中），但会标记未保存变化。
- `ControllerManager` 持有运行时 controller：`controllerId`、随机 token、`actorId`、kind、创建时间和最近活动时间。`claim` 支持显式 actor 恢复、`reuse` 领取第一个空闲同类型角色、创建新角色、强制 reclaim 和改名，并用 TTL 判断过期 controller。
- controller token 只可读取/命令自己的角色；host token 可以读取任意世界视图和创建 controller，但不能直接命令角色，也不能领取账号角色。

## 地形生成

地形代码集中在 [`terrain/`](terrain/)；完整技术说明见 [`terrain/README.md`](terrain/README.md)，模型依据和限制见 [`terrain/LITERATURE.md`](terrain/LITERATURE.md)。当前唯一注册的 generator 是 `terrain-v2`。

- **单一根与因果层。** 依赖图是 `SeedTree -> PlateField -> ElevationField -> ClimateField / HydrologyField`，另有 `SeedTree -> LatitudeLayout -> ClimateField`。`SeedTree` 由世界种子和 generator ID 构造；空间根熵仍唯一归属 `PlateField`。`WorldModel` 另外从同一个 `SeedTree` 一次性派生 `LatitudeLayout`（五个纬度带的宽度与赤道位置，采样 O(1)）。本轮气候按单向链计算：年平均晴天太阳能量 → 温度（太阳能量、海拔递减、海陆水体热力）→ 温度梯度风 → 海面水汽输送/地形抬升 → 湿度；`LatitudeLayout` 只提供种子化纬度和带标签，旧 plateau 温度不再驱动 `ClimateField`。**不做反馈环**：湿度不回写温度或风。`WorldModel.sample` 组合出八个字段：elevation、slope、temperature、humidity、flow、wind_x、wind_y、solar_energy。
- **九种地形模块。** `TerrainModule` 只声明 `spec` 并实现 `generate(ctx, x, y)`；`TerrainSpec` 带 `id`、`key`、`name`、`walkable`、`variants`、`base_weight`、`integrity`、`local_integrity`、`habitat` 和 `compatibility`。当前模块是草地（0，可走）、河流（1，不可走）、湿地（2，可走）、小溪（3，可走）、江（4，不可走）、海洋（5，不可走）、苔原（6，可走）、雪地（7，可走）、河滩（8，可走）；四个水系统地形共享 `WaterSystemTerrain`。所有地形都有 4 个变体。每个模块用生境带声明接受范围，样本越界时 `membership=0`、不参与抽取：草地 gate 温度（≥0.45，软边到 0.40），极地/寒带不再由草地占格；苔原、雪地、河滩使用太阳能导出的温度/湿度范围。河滩是低洼湿润、flow 适中处的冲积带近似（不能用纯字段表达临河栅格邻接）。
- **逐格选择。** 每个格按字段生境带得到候选和 claim：`base_weight * membership * (1 + integrity * overall_support) * (1 + local_integrity * local_support)`。`overall_support` 从周围 8 个区块的固定 5×5 字段采样点计算，`local_support` 从周围 8 格的字段计算；两者只调用纯字段函数，从不读取已生成区块。候选对按相合性做共享/排他仲裁：强度取两个方向的较小值；排他对比较 claim，共享对用根派生 hash 在按 claim 偏置后的概率中选择；所有配对胜场最多者胜，平局比较 claim 和地形 id。hash 只依赖根种子、格坐标和无序地形对，因此结果与候选顺序、区块划分和生成顺序无关。
- **没有区块组成。** 生成器不再计算区块基础权重、整体性、相合性组成或 `min_share`，也不按“区块出现概率”分配地形；区块只是 16×16 个逐格结果的存储单位。旧 `terrain-v1` 与新生成器不兼容。
- **tile 与注册表。** tile 编码是 `terrain_id * 16 + variant`。`TerrainRegistry` 负责 `encode/decode`、变体范围校验、可走性和名称；`ChunkManager` 在加载、`put_chunk` 和生成时校验。
- **显示。** `terrain/display/appearance.py` 只保存与 Qt 无关的样式、四色调色板和 `walk_animation_scale`；UI 按 `generator` 和 `terrain_id` 选用贴图，不认识地形规则。湿地和小溪的客户端行走动画倍率为 1.8，只影响动画，服务端移动不变。静态地形/结构贴图由 `adventure/sprites.py` 从 `adventure/assets/` 的 PNG 校验、预缩放并缓存；当前是旧 painter 导出的代码生成图（见 [`assets/README.md`](assets/README.md)），`ui.py` 不再含地形/结构程序化 painter。
- **工具。** `python -m adventure.terrain.tools.preview` 输出只读 ASCII 预览。运行时只注册 `terrain-v2`；`empty-v1`、`terrain-v1` 和未知 generator 都直接报错；旧 `terrain-v1` 迁移工具已删除。

## 进程管理者

- `WorldCatalog` 只扫描 `saves/worlds/*/world.msgpack`，生成 `WorldSummary`：角色总数、人类/AI 数量、区块数、更新时间等。
- `LocalGameSession` 管理一个服务端和零到多个客户端。`start()` 启动服务端和第一个客户端；`start_client(name)` 为管理界面的“添加玩家”启动额外客户端。客户端不各自请求停服；`stop()` 负责终止所有客户端并请求服务端保存退出。Windows 冻结构建用 `taskkill /T` 清理整棵进程树。
- 桌面 `Client` 当前先用 host token 调用 `/api/controllers`，以 `{kind: "human", reuse: true}` 领取第一个空闲的**无账号**人类角色（没有则新建），再以自己的 controller token 读取视野和发送命令；退出时释放 controller。账号角色的登录 UI 由后续任务接入。
- `WorldListWindow` 展示世界列表、启动/停止世界、添加玩家；它不打开世界，只调用 `WorldCatalog` 和 `LocalGameSession`。

## 客户端网络与预测

桌面客户端的正式入口在首次同步加入、取得初始视野后，把后续网络操作交给后台线程：

- `remote_worker.py` 的 `RemoteWorker` 只有一个守护线程，按顺序执行队列中的视野请求、移动命令、通用命令（`queue_command`）和只读生态摘要请求（`queue_ecology_debug`）；所有 HTTP 请求都通过二进制 `_request_wire` 发出。UI 线程通过 `poll()` 取回 `ViewEvent` / `MoveEvent` / `CommandEvent` / `EcologyEvent`，不会等待服务端。
- `client_session.py` 的 `ClientSession` 在 UI 线程维护权威自身位置和最多 3 个未确认预测步。每次移动先更新本地预测并排队发送一个单步命令；命令确认后按权威位置重新计算剩余预测，被地形或角色挡住时回滚并记录对应方向的重试冷却。确认顺序由 worker 的单线程队列保证。
- `ClientSession.queue_command(command)` 走同一顺序队列发送 `interact` / `inventory_move` / `inventory` 等非移动命令，不阻塞 UI、不影响移动预测。`CommandEvent` 返回后，`_apply_command` 用响应里的权威 `inventory` / `revision` 更新 `RemoteWorld`，通过 `on_command_result` 通知窗口显示提示，并请求一次新视野以尽快拿到花丛/地块变化。`RemoteWorld._apply_state` 也解析 view 顶层的 `inventory`；缺少该键时保留最近一次已知物品栏。
- 视野请求由 `ClientSession` 限频：默认最多约 0.5 秒一次，且始终最多一个在途；后台视野请求比可见视口多取 8 格边距，用来覆盖未确认预测和两次同步之间的移动。每次移动不再顺手请求整张视野，也不会因为按键自动重复发请求。
- 预测窗口满、处于障碍冷却或正在重同步时只做本地重试计时，不发网络请求。窗口内未确认命令最多为 3 个，worker 一次只发送一个请求。
- 网络错误不会让客户端退出：视野请求失败后下次限频重试并显示同步状态；移动命令失败（可能服务端已执行，也可能没有）时清空预测并请求一次新视野作为权威纠正，不盲目重发命令。默认单次 HTTP 超时为 30 秒，避免把慢区块生成误判成断线。
- 没有 background session 时，`MainWindow` 仍可使用同步 `RemoteWorld` 路径（测试和截图脚本）。正式客户端始终通过 `run_client` 创建带 worker 的 `ClientSession`。
- F3 打开/关闭紧凑只读生态调试浮层（默认隐藏）：仅打开时约每秒在后台线程请求 `GET /api/world/ecology`（`RemoteWorld.fetch_ecology_debug()`），关闭即停；不抢焦点、不阻塞输入、不影响地图/背包/聊天。`RemoteWorker.queue_ecology_debug()` 也提供异步 `EcologyEvent` 路径。

## 服务端和 API v6

- **`GET /api/world`**：世界元数据、`worldId`、`worldName` 和全部角色。
- **`GET /api/world/view?center=&width=&height=`**：以 center 角色为中心的完整视野和全部角色，顶层带按请求派生的 `solar`。
- **`GET /api/world/observe?center=&radius=&since=&waitMs=`**：紧凑观察，支持 revision 长轮询，顶层带 `solar`（无中心角色时为 `null`）。
- **`GET /api/world/ecology`**：只读生态调试摘要（`EcologyManager.debug_summary()`），host/controller 均可并受世界头守卫；不触发模拟、不登记兴趣、不写盘。
- **`POST /api/controllers`**：host token 创建 controller。请求字段为 `kind`、`actorId`、`reuse`、`name`、`spawnNearActorId`、`rename`、`force`；返回 controller token。
- **`POST /api/controllers/release`**：controller token 释放自身。
- **`POST /api/actors/<actorId>/commands`**：controller 对自己的角色执行统一命令。
- **`POST /api/shutdown`**：只有 host token 且宿主传入回调时可用。
- **二进制传输**：所有响应和非空 POST 请求体是标准 MessagePack（`Content-Type: application/x-msgpack`，响应无 charset），由零依赖 `adventure/wire.py` 的 `pack_wire`/`unpack_wire` 编解码；没有 JSON fallback。空 POST 请求体按 `{}` 处理；非空请求体缺少/错误 Content-Type 返回 415，解码失败返回 400，错误包仍为二进制 `{ok:false,error:{code,message}}`。URL/查询串/Authorization 头不变；`session.json` 仍是 JSON，世界存档是二进制 `world.msgpack`；`API_VERSION=6`，会话文件写 `apiVersion: 6` 并含 `joinCode`/`presenceGraceSeconds`。
- **账号/presence**：`adventure/accounts.py` 的 `AccountStore` 随世界保存；`POST /api/accounts/register` 用当前 join code 注册，`login` 用昵称+密码，`resume` 用持久 resumeToken 自动接管（resume 不轮换 token；register/login 发新 token 并撤销旧 token；logout 撤销 token 和 controllers）。新 login/resume 总是撤销旧 controller。默认 grace 30 秒；在线 controller 请求刷新心跳，tick/API 访问 lazy 隐藏过期账号角色，`heartbeat` 可恢复；隐藏角色不在公开 actors/碰撞生成/聊天 audience 中，不能执行命令，读档后所有账号角色初始隐藏。
- host token 来自会话文件；controller token 由服务端发放并只在进程内保存。服务端校验 `X-Adventure-World` 时先于任何状态读写，返回 `409 WORLD_MISMATCH`。
- 控制权检查在 API 层完成；`World` 只处理 actorId 对应的命令。没有旧版的专门路由。
- AI 插件用 host token 读取观察（`observe` 不发世界头，以便检测切换），用 controller token 执行工具和固定动作；controller 过期或服务端重启时，本地无账号 actor 仍可由 host token 重新认领，账号角色必须用账号 login/resume（插件接入另行完成）。

## 快照和事件

- `World.view_snapshot(center, width, height, *, now=None)` 返回 `worldId`、`worldName`、`generator`、`selfActorId`、`self`、全部 `actors`、中心角色可见的 `chat`、中心角色的 `inventory`、`body`、`resting`、该视野内可见的 `entities`/`creatures`/`structures`/`campfires`、按中心角色 x 与 y 的种子纬度派生的顶层 `solar` 和以该角色为中心的 `view`；`World.observation_snapshot(center, radius, *, now=None)` 返回同样的世界/角色信息、`generator`、中心角色的 `chat`、中心角色的 `inventory`、`body`、`resting`（角色不存在时为 `null`）、可见的 `entities`/`creatures`/`structures`/`campfires`、`solar`（角色不存在时为 `null`）和 `area`。`self` 为 `null` 表示绑定角色在当前世界不存在；此时 `inventory` 为 `null`，`chat` 和这些列表为空。两个方法都会登记对应矩形的活跃区域兴趣（使用 `now` 或 ecology 时钟），并用同一个时间基准生成 `solar`；`creatures` 由区域 ecology 个体投影得到。**结构快照**：顶层 `structures` 列表只含对应矩形内的结构块，按 `(y, x)` 排序，每项恰好 `{kind, x, y, variant}`；`world_snapshot` 不加 `structures`。`view.walkable` 仍只描述地形；树和结构块的阻挡分别通过 `entities`/`structures` 列表和 `World.blocking_entity_at`/`blocking_structure_at` 查询。
- **纬度、季节与太阳时**：`adventure/solar.py`（仅标准库、无状态）定义 `SOLAR_DAY_SECONDS=1440.0`（游戏尺度：24 现实分钟一昼夜）、`SOLAR_YEAR_DAYS=365.2422`、`SOLAR_YEAR_SECONDS=SOLAR_YEAR_DAYS*SOLAR_DAY_SECONDS`、`AXIAL_TILT_DEGREES=23.44`、`CELLS_PER_SOLAR_HOUR=1024.0`（1 宏观区域列 = 15° 经度 = 1 太阳时）、`LONGITUDE_PERIOD_CELLS=24576.0`（经度绕行周期）。`phase=((epoch/SOLAR_DAY_SECONDS)+(x/LONGITUDE_PERIOD_CELLS))%1.0`（0 本地午夜、0.5 本地正午，向东 x 更大本地更晚），`season_angle=tau*(epoch/SOLAR_YEAR_SECONDS) mod tau`（`epoch=0` 为北半球春分，不对应真实公历），`decl=asin(sin(23.44°)*sin(season_angle))`，`H=tau*(phase-0.5)`，`sunElevation=sin(lat)*sin(decl)+cos(lat)*cos(decl)*cos(H)`；赤道春/秋分退化为原来的经度公式。`daylight` 仍在 -0.12..+0.12 间 smoothstep 0..1，`period` 仍为 `night`（≤-0.12）/`twilight`/`day`（≥+0.12）。`dayLengthHours` 与 sunrise/sunset 用几何地平线 0° 交点（关于本地正午对称），极昼 24h、极夜 0h 且 sunrise/sunset 为 `None`，极点春/秋分退化取 12h 极限；`longitudeDegrees` 绕回 `[0,360)`，`localHour` 在 `[0,24)`，`localClock` 是向下取整分钟的 24 小时 `HH:MM`。frozen `SolarSnapshot.sample(epoch,x,latitude_degrees=0.0)` 只保存 `epoch/x/latitude_degrees`（-90..90 北正），暴露这些属性、`sample_at(x)`（同 epoch 与纬度）/`advance(seconds)`（保持纬度、按新 epoch 重算季节）、`to_payload()`/健壮 `from_payload()`（无效或缺失返回 `None`）和 UI 用的 `daylight_at(snapshot,x)`。顶层 `solar` 的键恰好为 `epoch/x/latitudeDegrees/longitudeDegrees/longitudePeriodCells/dayLengthSeconds/phase/localHour/localClock/sunElevation/daylight/period/seasonAngleDegrees/declinationDegrees/dayLengthHours/sunriseLocalHour/sunsetLocalHour`；`dayLengthSeconds` 固定为完整太阳日周期 1440 秒，`dayLengthHours` 才是当前纬度/季节的昼长。`World.view_snapshot`/`observation_snapshot` 用中心角色 `y` 经 `LatitudeLayout.latitude_degrees_at(y)`（以 `layout.center` 为赤道，`(center-y)*90/boundary_distances[3]`，y 越小越北为正，极地/遥远之地边界 ±90°，更远夹紧）得到纬度；该 layout 由种子树派生并与地形气候模型共享。该派生对象**不进入 `world_snapshot`、不写入任何存档字段**，季节/纬度也没有持久状态；当前 `SAVE_FORMAT` 为 7（由结构层新增），`API_VERSION` 仍为 5。
- 桌面 UI 只依赖 `RemoteWorld`（claim 后拥有 `actor_id`、`self_actor`、`actors`、`inventory`、`entities`、`creatures`、`structures`、`view`、`solar`），不打开 `World`；`refresh_view(width, height)` 更新状态，`command(command)` 发送通用命令。`RemoteWorld.structures` 解析可选顶层 `structures` 为 `(kind, x, y, variant)` 轻量对象元组并维护 `structure_count`（缺失/非法为 `()`，不破坏 view；`fetch_map()` 返回原始 state，不更新该缓存）。`RemoteWorld.solar` 解析可选顶层 `solar` 为 `SolarSnapshot | None`（缺失/非法为 `None`，不影响其他状态）；`solar_at(x)`/`daylight_at(x)` 在同一 epoch 与纬度重采样其他列，`fetch_map()` 返回原始 state。`GameCanvas` 在地形 tile 之后、暗角/景物/实体/角色之前调用 `_draw_structures`，按相机偏移把 `wall`（3 变体）、`pillar`（2）、`floor`（4）、`rubble`（4）的缓存 pixmap 画到格子（来自 `load_structure_pixmaps` 的 PNG 占位图）；全部使用 `structures` 而不走 `entities`，缺失 `structures` 属性时 no-op；太阳夜色渐变仍是最后图层。`MapCanvas` 在既有实体/生物/角色标记之下加入结构块紧凑标记（`floor`/`rubble` 更淡）并在图例保留对应“残墙/石柱/石板/碎石”项，`MapWindow` 信息栏追加 `结构 N`。UI 的 `MainWindow` 顶栏 `solar_label` 与主/地图画布按每列本地白昼绘制 28 段半透明冷蓝灰夜色渐变（峰值 alpha 128；白昼为 0；无全局开关），所有列复用快照的同一纬度与季节；专用 0.5 秒计时器从快照 epoch 按单调时钟推进标签与重绘（不依赖 world revision/网络），关闭即停。`solar_label` 提示说明经度/纬度/季节约定并动态显示纬度、太阳赤纬与昼长；地图信息标签追加太阳时/时段、纬度与昼长；缺失 solar 时不显示芯片、不染色、不报错。
- **静态贴图。** `GameCanvas._build_tile_pixmaps` / `_build_structure_pixmaps` 只调用 `sprites.load_terrain_pixmaps` / `load_structure_pixmaps`；`_tile_pixmaps` 保留 tile code 键并与 `MapCanvas` 共用，`_structure_pixmaps` 以 `(kind, variant)` 为键。`adventure/sprites.py` 用 `importlib.resources` 定位 `adventure/assets`，构造画布时校验 49 个 PNG（九种地形 ×4 变体 + 13 个结构块；存在、可加载、方形、≥16 px、有 alpha），按格像素 `CELL_SIZE × ceil(devicePixelRatio)` 预缩放并进程级缓存 QImage（画布构造时再转为 QPixmap）；`paintEvent` 不读盘，缺图不回退程序化绘制（`SpriteAssetError`）。默认 `DEFAULT_SAMPLING="smooth"`。当前 49 张是从旧程序化 painter 导出或由地形模块生成的代码图（外部 Kenney 素材已弃用）。命名、替换说明与打包见 [`assets/README.md`](assets/README.md)。
- AI watcher 以自己 actor 的位置为中心比较 5×5 地形和所有其他 actor。事件类型是 `actor_entered`、`actor_left`、`actor_moved`、`terrain_changed`；角色事件携带 name/kind/actorId。
- 每个 AI 绑定有自己的 watcher、dispatcher、策略和持久化语义事件日志（`adventure-plugin/data/event-log/<world>/<actor>.jsonl`，默认保留最近 500 条；`retentionMaxEvents` 50–5000 可立即裁剪）。**所有语义事件在注意力筛选和去重/冷却之前先写日志**，low/silent/ignored/cooldown/重复事件不丢；重复事件带 `duplicateOf`。日志含按绑定递增的 eventId、时间、revision、类型、语义指纹、完整 payload、当时 self、等级/来源、脚本结果/错误。插件不在运行时不能补录。切换世界时 watcher 清基线、清排队通知；同世界重启时保留绑定并续接。旧 per-type 规则（level 0–3、action/wakeAt）是回退；`attentionRules` 首条匹配决定 `level<wakeAt` 跑声明式 script（`ignore`/`say`/`follow`/`interact`）或 `level>=wakeAt`/L4 special 通知（不跑 script）。`[special]` 带标记且优先展示；3 秒语义窗口内相同指纹只写日志、不重复通知/执行；`cooldownMs`（上限 300000）对通知和 script 都生效。`follow` 仍追赶事件 actor（地形事件追最近 actor）。
- `adventure_events` 可查询绑定日志（limit 1–100、beforeId/afterId、type、minLevel/maxLevel、includeDuplicates，最新优先）并用 `eventId+setLevel` 覆写单条记录的等级/来源（不重放脚本、不再次通知；未来行为须改 `attentionRules`）。

## 存档

- 当前只写、只读 **format 8** 的 **`world.msgpack`**（MessagePack，`adventure.wire`）：必需顶层键包括 `format/worldId/worldName/generator/seed/chunkSize/actors/chat/entities/structures/ecology/chunks/inventories/bodies/campfires/twig_cooldowns/resting/flower_regrowth/accounts/createdAt/updatedAt`。`structures` 固定 `{version: 1, populatedChunks: [...], blocks: [{kind,x,y,variant}]}`；`populatedChunks` 让已处理区块不重掷、不重生成，读档校验 version/chunk key/block 字段/已知块/变体/重复格；没有旧结构字段 fallback。`ecology` 版本 5 保存 forage/人口/`foodWeb`/个体列表/`updatedAt`/`migrationCooldown`/`interest`；`accounts` v1 保存 passwordHash/resumeTokenHash/resumeRevision 等，不保存明文密码或 resumeToken。
- 太阳时/昼夜/季节/纬度是请求时从 snapshot 的绝对时间、角色 x 与由种子纬度布局换算的角色 y 推导的只读信息，不进入存档，也没有 `solar` 顶层键或每世界 day/季节字段；存档 schema 为 format 8（生存版新增身体/双手/篝火状态）。
- format 8 要求所有必需顶层键、非空且 ID 不重复的 actors、已注册的 generator、当前版本 `structures` 和 ecology/account schema；任何缺失或非法字段都抛 `SaveError`。**不再支持旧 format 7 及更早、旧 JSON、旧 `creatures`、旧 ecology v1–v4、legacy foodWeb、旧兔/鸟/狐 agent 迁移、chat audience 缺失 fallback、缺少顶层键的空状态 fallback。** 新存档始终写出所有必需键和当前身体/双手/火/结构/生命史/flock 字段，读档不重抽结构或实体。
- 运行时不为任何旧格式提供读取或迁移分支；旧存档直接删除。
- 当前只注册 `terrain-v2`；未知 generator、`empty-v1`、`terrain-v1` 和超出当前 generator 变体范围的 tile code 都直接报错。不做跨 generator 兼容，旧迁移工具已删除。

## 插件侧

- `AdventureHttpService` 实现共享服务：账号注册/登录/恢复、controller 授权、host 读取、actor 命令和心跳。`registerAccount`/`loginAccount`/`resumeAccount` 返回服务器 controller，旧 host-token 创建/认领入口已删除。`bindAdventureService(service, {worldId, actorId}, {controllerOwner})` 把服务收窄到一个角色和一个 DSH 顶层对话。
- 绑定文件 v3 是 `{version, bindings: { agentId: { worldId, actorId } }}`，支持多个 AI 智能体。读取时要求 version 3 和 map 结构；其他结构按无效文件处理。
- 插件为每个有 controller 的根对话创建 watcher、dispatcher、bound service、心跳和策略；顶层对话之间不共享 controller 授权。新对话自动 resume 同一账号角色后，旧对话的 watcher/心跳停止并收到接管提示，避免自动反抢。事件策略库当前为 **v4**，以 `worldId/actorId` 为键保存，旧版本会被拒绝而不是迁移。每个绑定的 JSONL 事件日志与 `.meta.json` 存在插件数据目录，不写入游戏存档。
- 账号凭据文件 `data/account.json`（version 1）只保存 resumeToken 和必要的 world/actor 元数据，不保存密码或 controller token。工具通过 `getBinding`/`prepareAgent` 要求账号绑定，通过 `getServiceFor` 获取 actor-bound 适配器。注册到 DSH 的是十一个 `adventure_*` 工具：`adventure_login`、`adventure_logout`、`adventure_get_state`、`adventure_move`、`adventure_say`、`adventure_interact`、`adventure_inventory`、`adventure_use_item`、`adventure_rest`、`adventure_events`、`adventure_event_policy`；不存在 `adventure_join`。只有 subagent tree 的 root 对话可以自动恢复或使用账号。
- 每个根对话的系统提示词会显示当前账号/绑定、完整注意力/事件策略，并提醒所有语义事件先入日志、低等级走脚本/记录、高等级通知、L4 是 `[special]`；未登录的根对话收到的是 `adventure_login` 指引，委派子智能体只收到“账号属于主对话”的提示，未绑定角色不会产生自动事件。
- 绑定文件、策略库、事件日志、watcher 和 controller token 都不写入游戏存档；host token 来自本地会话文件，controller 授权只保存在插件内存中。resumeToken 只在插件本地凭据文件中保存（密码只在登录请求中使用，不落盘）。

## 文件位置

| 文件 | 内容 |
|---|---|
| [`actors.py`](actors.py) | `Actor`、`ActorManager`、`BlockedBy`、`MoveOutcome`、`SpawnOutcome` |
| [`inventory.py`](inventory.py) | 物品定义（花簇/树莓/枯枝）、堆叠上限、`Inventory`/`InventoryStore`（右手 3 + 左手 3 + 背包 27）、校验与序列化 |
| [`controllers.py`](controllers.py) | 运行时 controller 注册、actor claim 和 TTL |
| [`terrain/`](terrain/) | 字段模型（板块/高程/气候/水文）、九种地形模块、逐格选择/仲裁、外观元数据、预览工具 |
| [`world.py`](world.py) | `World`、format 8 二进制存档、通用命令、双手/背包/采集/篝火/休息/睡眠、身体与流感 tick、结构后层/实体/生物接入、共享 `tick`、view/observe 快照、账号/presence |
| [`body.py`](body.py) | 五项可见数值、隐藏健康/strain、饥饿的两层饱食/储备、至少 4 游戏小时的睡眠与质量/睡眠债/强精力恢复、寒冷分级与取暖、口渴、流感（含无发热路径）、移动/恢复行为修正、离线暂停 |
| [`structures/`](structures/) | 独立 post-terrain 结构层：块调色板、spec/Protocol/context、registry/manager、首个 `ruined_foundation` 模块与持久化校验 |
| [`solar.py`](solar.py) | 无状态纬度/季节太阳时和年平均晴天太阳能量：`SolarSnapshot`、`annual_mean_clear_sky_insolation`、payload 校验、`daylight_at` |
| [`entities.py`](entities.py) | `EntitySpec`/`EntityModule`/`EntityRegistry` 与默认 tree/raspberry_bush/rock/stump 模块、环境适宜度×森林覆盖的树密度与阔叶/针叶变体、惰性生成、阻挡查询、通用采集与再生 |
| [`creatures.py`](creatures.py) | `Creature` 数据形状（P5 生命史可选字段）、`MovementTraits` 和区域个体池 `CreatureAgentPool`（确定性移动代理） |
| [`ecology/`](ecology/) | P1 核心（物种/行为/注册表/区域随机）、P2 区域生态、P4 食物网抽样（已接入状态）、P5 个体生命史、P6 可遗传行为/选择校准、P7 鸟群 boids/飞行取食停栖、P8 lazy 离线/狐迁移/兴趣持久化/debug（`lifecycle.py`、`LifeHistoryTraits`、`FlockTraits`、`manager.py`、`defaults.py`、`interest.py`） |
| [`simulation.py`](simulation.py) | 服务端共享 `WorldSimulation` 后台 tick 与保存节奏 |
| [`api.py`](api.py) | API v6、MessagePack HTTP 传输、账号/controller 权限、joinCode/presence、JSON 会话文件 |
| [`accounts.py`](accounts.py) | 账号凭据/密码哈希、resumeToken hash 与 revision、join code 校验 |
| [`wire.py`](wire.py) | 零依赖的标准 MessagePack 子集编解码（`pack_wire`/`unpack_wire`） |
| [`client.py`](client.py) | `RemoteWorld`、controller 加入/释放、本地客户端入口 |
| [`remote_worker.py`](remote_worker.py) | 后台 HTTP 传输：顺序命令队列、限频视野请求、连接凭据 |
| [`client_session.py`](client_session.py) | UI 线程预测/纠正状态机：最多 3 个预测步、视野合并、错误重同步 |
| [`processes.py`](processes.py) | 服务端和多客户端进程管理、冻结构建、进程树关闭 |
| [`launcher.py`](launcher.py) | 世界列表、启动/停止、添加本机玩家 |
| [`ui.py`](ui.py) | PySide6 多角色画面、地形/结构块/实体/生物/篝火绘制、输入、动画、HUD、左右手两组手栏与背包面板、H 身体面板/症状条、按列夜色渐变与太阳时芯片/地图信息 |
| [`sprites.py`](sprites.py) | 静态贴图 loader：`importlib.resources` 定位、37 文件校验、按格像素预缩放缓存、采样模式 |
| [`assets/`](assets/README.md) | 静态 terrain/structure 占位 PNG（49 个）及命名/替换说明 |
| [`paths.py`](paths.py) | 源码/冻结版本数据路径 |
| [`world_store.py`](world_store.py) | 世界目录和摘要 |
| [`entrypoint.py`](entrypoint.py) | 单文件 exe 的 manager/server/client 分发 |
| [`tests/`](tests/) | 多角色核心、API、客户端、后台预测/纠正、实体/生物/物品栏跨系统、UI、进程测试 |
| [`../packaging/`](../packaging/) | PyInstaller 和 MSIX 资源 |
| [`../adventure-plugin/`](../adventure-plugin/README.md) | DSH 多智能体角色插件 |
