# 冒险世界 · 通用角色与控制者

这是冒险游戏的原型：地形由纯字段逐格程序化生成并按需保存。当前 generator 是 `terrain-v2`，包含草地、河流、湿地、小溪、江和海洋六种地形。一个世界可以同时包含多个角色（人类或 AI），由不同的 **controller** 驱动。程序分成三个部分：

- **管理界面**（`python -m adventure`）：世界列表，新建/删除世界，启动/停止服务端和本地客户端。
- **服务端**（`python -m adventure.server`）：唯一持有可变 `World` 和存档的进程，提供本地 HTTP API。
- **客户端**（`python -m adventure.client`）：PySide6 桌面窗口，认领一个人类角色，通过 HTTP 读取视野并发送移动命令。

管理界面启动一个世界后，服务端先启动，随后打开一个客户端。这个客户端领取世界中第一个空闲的人类角色；新世界会预先带一个名为 `Human` 的角色。“添加玩家”会再打开一个客户端窗口；每个客户端领取一个空闲的人类角色，没有空闲角色时新建一个。关闭所有客户端后，本地服务端自动停止；“停止世界”或关闭管理界面也会停止所有进程。

![世界管理界面](../docs/screenshots/adventure-world-list.png)

![地形与多个角色共用同一世界](../docs/screenshots/adventure-worldgen-ai.png)

## 角色、控制器和命令

- **Actor（角色）**：持久化在存档里，具有稳定的 `actorId`、`kind`（`human` / `ai`）、名称、位置和步数。新世界预先带一个人类角色，没有额外的“主角色”槽位。
- **Controller（控制者）**：服务端在运行时发放的控制器。每个控制器通过随机 token 授权一个角色；人类客户端和 AI 智能体都走同一条控制链。会话文件里的 token 是本地 host token，只用于创建控制器、读取世界和停服。
- **Command（命令）**：`move`、`say`、`interact`、`inventory` 和 `inventory_move`。移动命令统一接受 `dx`、`dy` 和 `steps`（1–64）；移动会在地形或其他角色前停下，并返回结构化的 `blockedBy`。成功的 `say` 除显示 speech bubble 外还会写入附近公开聊天记录（见“附近公开聊天”）。人类和 AI 使用完全相同的命令路由、碰撞规则、物品栏和采集规则。
- **领取规则**：`POST /api/controllers` 可以用显式 `actorId` 恢复自己的角色，用 `reuse` 领取第一个空闲的同类型角色，或直接新建一个角色。人类客户端使用 `reuse: true`；AI 插件第一次创建自己的角色，之后按绑定的 `actorId` 恢复。
- **世界隔离**：会话、AI 状态和事件都包含 `worldId` 和 `worldName`。`X-Adventure-World` 不匹配时，服务端在读写前返回 `409 WORLD_MISMATCH`。AI 绑定保存为 `{worldId, actorId}`：同一世界重启自动续接，切换世界必须重新 `adventure_join`。
- **多 AI**：插件为每个绑定的智能体保存独立绑定、watcher 和事件策略。每个智能体领取自己的 AI 角色；多个 AI 可以同时在同一个世界活动。
- **多人类**：本机可以打开多个客户端窗口；每个客户端领取一个空闲的人类角色，没有时新建一个。

## 地形生成（terrain-v2）

地形代码集中在 [`adventure/terrain/`](terrain/)。当前唯一注册的 generator 是 `terrain-v2`：世界从单一根熵派生板块场，再由板块场派生高程、坡度和气候，最后由高程、有效水分源强和 D8 汇流得到 flow。所有字段都是世界坐标上的纯函数，按需采样，地图无限延伸。分层、参数、算法和限制见 [`terrain/README.md`](terrain/README.md)，模型依据和文献见 [`terrain/LITERATURE.md`](terrain/LITERATURE.md)。

- 六种地形：草地（id 0，可走）、河流（id 1，不可走）、湿地（id 2，可走）、小溪（id 3，可走）、江（id 4，不可走）、海洋（id 5，不可走）。河、湿地、小溪、江共享水系统地形基类。
- 生成器按单元格选择地形：每个候选的 claim 由生境带成员、`base_weight`、区块邻域 `integrity` 和邻格 `local_integrity` 支持相乘得到；支持值只从纯字段函数采样，不读取已生成区块。候选两两按相合性做共享/排他仲裁，最终每格仍只有一种地形。
- 不再按区块计算整体性、相合性组成或出现概率，也不存在区块生成顺序依赖。旧 `terrain-v1` 世界不会在运行时兼容，需用迁移工具转换为 `terrain-v2`。
- 预览使用 `python -m adventure.terrain.tools.preview`，迁移使用 `python -m adventure.terrain.tools.migrate_worlds`。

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
- 兔/狐移动仍使用确定性游荡代理（P5 不替换移动实现），但觅食/捕食、饥饿/休息、繁殖和死亡由同一个中央生命史调度器按活跃 local 区域推进。**P7 鸟**改为独立真实个体：只吃已有 FoodWeb 的 `seeds_insects` 区域 ForageField（不碰草/兔/狐，也不是狐的猎物；legacy 无 web 继续按 trait fallback），消耗真实种子/昆虫场并按 P0 logistic 再生；`EnergySpec` 的维持/activity、飞行（`flight_activity_fraction=1.0`）、取食（0.6）和停栖（0.25）成本由 `FlockTraits` 数据驱动，能量≤0 饥饿死亡且不补位。`FlockTraits` 以邻域半径、分离半径/权重、对齐/凝聚/归巢/游荡权重实现每只鸟的真实 boids 移动，速度节奏沿用 `MovementTraits`；中央调度器按能量分数和计时驱动 `perched/flying/foraging` 状态，飞行可越过任意地形，但 home/perch 点始终取有效陆地点（近似地形约束）。鸟有两个不同成熟亲本、能量/年龄/间隔、P5 同款 PICK/BLEND 继承与突变的真实繁殖；`max_group_size=6` 只限制继续出生、不补位，形成 2–6 只小群。新增 `Creature` 字段 `flockId/homeX/homeY/perchX/perchY/state/stateUntil`（兔/狐不设置，payload 形状不变）。鸟可飞越任意地形；生物不阻挡角色；地面代理不会在 tick 中生成新区块（已生成区块使用真实地形/树检查，未生成区块使用纯高程陆地代理）。
- **P8 核心离线/迁移**：`World.tick(now)` 只对**活跃 local 区域**做完整 P5/P6/P7 个体模拟：view/observe 请求矩形登记兴趣，TTL 默认 60 秒（可配置），最多 16 个活跃 local 区域（可配置），超出按最近兴趣确定性淘汰。非活跃区不再永远冻结，而是**懒粗推进（lazy catch-up）**：区域再次被激活、或作为 macro 狐迁移的宿主/候选被探测时，按保存的 `updatedAt` 时间差执行一次有界粗更新（forage 整段再生，存活 agents 的闭合代谢/真实取食/有限捕食，合格成对亲本每位至多一胎；最多 `offline_agent_budget=128` agents、至多 `offline_max_births_per_region=16` 只新生、至多 `offline_max_predation_kills_per_region=8` 次捕食）。不逐 0.25s 回放、不按 target 补位；灭绝不复生；保留 agents 和真实基因，不重抽、不强行收敛。宏观众多未触碰区域保持存档状态，不做全图每 tick 扫描。`EcologyConfig` 还可设置 `predator_migration_cooldown_seconds=1800`。`World.tick` 返回新增 `offlineRegionsAdvanced/offlineAgentSteps/offlineBirths/offlineDeaths/offlinePredationKills/predatorMigrations`。
- **P8 macro 狐迁移**：狐仍只占 0–1 个 macro 单位、仍只吃真实 `rabbit`（不是鸟）。若宿主 local 没有可达真实兔（或 macro web 无 rabbit→fox link），且冷却已过，就在同一 macro 的 local 候选中按距离/坐标确定性查找有真实兔、兔承载量>0 且没有其他 macro 狐的宿主；目标 local 不存在时按需生成、保留其新抽样 web、不重抽既有 web。迁移移动原狐个体（ID/能量/年龄/基因不变，只改宿主坐标与 `macro.homeLocal`），不复制、不双计数；同步 macro/local populations；无合适宿主则留在原处并按 P5 规则可能饥饿死亡，无 target 补位。`migrationCooldown` 写入 macro 存档。`EcologyManager.debug_summary()` 只读返回 active/inactive regions、offline catchups/agent steps/births/deaths、migration 数、interest sequence/evictions 等摘要；通过只读 `GET /api/world/ecology` 暴露，不触发模拟、登记兴趣或写盘。
- **P8 兴趣持久化**：`InterestTracker` 的 records（`x/y/lastAt/sequence`）、TTL、cap、sequence 和累计 evictions 写入 `ecology.interest`；读档时按当前 clock prune，超限恢复时按同一确定性顺序淘汰；旧 v1–v4 没有该字段按空处理。可调用 `EcologyManager.clear_interest()` 清空。`updatedAt` 现在也写入每个已模拟 region（旧档缺失时按当前时间开始，不追溯未知关机间隔）。真实服务端进程运行 `WorldSimulation` 后台线程（默认每 0.25 秒 tick，最多每 15 秒保存一次，停服时最终保存）；`World` 本身不启动线程。
- 区域生态通过 `World.ecology` 访问（`EcologyConfig` / `World(interest_ttl_seconds=..., max_active_local_regions=..., ecology_clock=..., ecology_config=..., ecology_registry=...)` 配置）：`region_state(RegionKey)`、`region_habitat(RegionKey)`、`carrying_capacity(region, species)`、`active_local_regions()`、`consume_forage(region, forage_key, amount)`、`scale_registry(scale)`、`scale_species_keys(scale)`、`registry`、`to_payload()`、`debug_summary()`、`clear_interest()`。`RegionState.food_web` 是保存的 `FoodWeb`（旧 P2 区域为 `None`），`RegionState.habitat` 是运行时的近似 `RegionHabitat`。`EcologyConfig(food_web_config=FoodWebConfig(...))` 可调整未来区域的 P4 抽样。`World` 也提供 `active_local_regions()`、`register_interest_rect(...)` 和 `consume_forage(...)` 的便捷入口。区域状态由稀疏确定性高程采样估计陆地/草场/habitat（elevation/slope 来自样本；temperature 取 field_model 的 `ClimateField.temperature(区域中心)`；humidity/flow 是陆地比例粗代理；wind 为 0；地形只近似为 grass/wetland/ocean），不为了估计资源生成整区区块或逐格模拟。
- 花丛再生通过 `World.add_tick_listener(callback)` 接入同一个 tick 循环（`World` 初始化时已注册）；回调签名是 `callback(world, now) -> int | bool`，返回状态变化数量。其他周期系统也应使用这个机制，不要另起线程。
- `view` 和 `observation` 快照新增顶层 `entities`、`creatures` 列表，只包含该视野/观察区域内的项；两个请求都会登记对应矩形的区域兴趣。两者还包含顶层 `chat` 列表，见下方“附近公开聊天”。`world` 快照保持原来的字段。

## 附近公开聊天

- **`say`**：继续使用原有文字校验、speech bubble 和 revision 递增行为。成功 say 时，服务端向每世界有序的全局聊天记录追加一条消息并立即保存。消息公共字段为 `id`、`at`、`actorId`、`name`、`kind`、`text`、`x`、`y`；其中 `name/kind/x/y` 是发送时角色快照，之后改名或移动不会改写旧消息。
- **听众与半径**：发送时按 Chebyshev（切比雪夫）距离计算 `audience`，所有距离 `<= CHAT_RADIUS = 7` 的角色（含说话者本人）都收到这条消息，即说话者周围 **15×15** 的方形范围。`audience` 是发送时固定快照，只保存在存档记录中并为 view/observe 过滤使用；对外快照不返回 `audience`。
- **数量上限**：每世界最多持久化 `CHAT_HISTORY_LIMIT = 200` 条，超过时丢弃最旧消息；`id` 是每世界从 1 开始递增的整数，重载后继续。`view_snapshot` / `observation_snapshot` 的顶层 `chat` 是该 center actor 在 audience 中的最近 `CHAT_SNAPSHOT_LIMIT = 50` 条，按时间/id 正序；说话者自己的消息也在其中。`observation_snapshot` 的中心角色不存在时 `chat` 为空列表。
- **读取**：`World.chat` 返回按顺序排列的只读 `ChatMessage` 元组；常量从 `adventure.chat` 或 `adventure.world` 导入。`chat` 是 format 5 的可选顶层键；旧存档缺少它时视为空聊天记录。

## 服务端 API v4

请求都需要 `Authorization: Bearer <token>`。host token 来自会话文件；actor token 来自 `POST /api/controllers`。

**传输编码**：所有 HTTP API 的响应体，以及非空 POST 请求体，都是标准 **MessagePack** 二进制，`Content-Type: application/x-msgpack`（响应不带 charset）；没有 JSON fallback。空 POST 请求体视为空 map `{}`。非空请求体若缺少或带错 Content-Type 返回 `415 UNSUPPORTED_MEDIA_TYPE`；Media type 大小写不敏感并允许 `; params`。错误包仍是 `{ok:false,error:{code,message}}`，但同样用二进制发送。URL、查询串和 `Authorization`/`X-Adventure-World` 头仍为文本；会话文件和存档文件仍是 JSON。`adventure/wire.py` 提供零依赖的 `pack_wire`/`unpack_wire`：支持 `null`、bool、64 位整数、有限浮点、UTF-8 字符串、list 和字符串键 dict（完整边界见该模块文档）；非法类型、越界整数、非有限数、截断/尾随字节、非法 map key 或过深嵌套都会抛 `WireEncodeError`/`WireDecodeError`。

| 方法与路径 | 用途 |
|---|---|
| `GET /api/world` | 世界元数据和全部角色 |
| `GET /api/world/view?center=<actorId>&width=&height=` | 以指定角色为中心的视野、全部角色、可见的 `entities`/`creatures`、最近可见 `chat` 和该角色的 `inventory` |
| `GET /api/world/observe?center=<actorId>&radius=&since=&waitMs=` | 紧凑观察、长轮询、可见的 `entities`/`creatures`、最近可见 `chat` 和该角色的 `inventory` |
| `GET /api/world/ecology` | 只读生态调试摘要（`EcologyManager.debug_summary()`；host/controller 均可，受世界头守卫）；不触发模拟、登记兴趣或写盘 |
| `POST /api/controllers` | 领取或创建角色，返回 controller token |
| `POST /api/controllers/release` | 释放 controller |
| `POST /api/actors/<actorId>/commands` | 对 controller 自己的角色执行 `move` / `say` / `interact` / `inventory` / `inventory_move` |
| `POST /api/shutdown` | 仅 host token 可用的本地停服 |

`POST /api/controllers` 的字段：`kind`（必填）、`actorId`、`reuse`、`name`、`spawnNearActorId`、`rename`、`force`。`actorId` 与 `reuse` 不能同时使用；`rename` 只能和 `actorId` 一起使用。controller 只能读取和命令自己的角色；host token 可以读取任意角色，但不能直接命令角色。

会话文件包含 `apiVersion: 4`、`capabilities`、端口、host token、`worldId`、`worldName`、`generator`、`controllerTtlSeconds` 等字段。世界快照和视野快照也带有 `generator`，客户端据此选择对应地形的显示定义。视野和观察快照的顶层还带有中心/自己角色的 `inventory`（`{"hotbar": [...], "backpack": [...]}`）、最近可见 `chat` 列表以及可见的 `entities`/`creatures` 列表。

## 物品栏、采集与花丛再生

- **物品栏**：所有人类和 AI 角色都有相同的 9 格 hotbar 和 27 格 backpack。服务端权威，随存档保存；view / observe 快照顶层返回中心角色的 `inventory`。物品定义在 `adventure/inventory.py`：`flower_cluster`（花簇）和 `raspberry`（树莓），每种最大堆叠 99（`MAX_STACK_SIZE`，每个 `ItemDefinition` 可单独覆盖）。堆叠形状为 `{"item": "<id>", "count": n}`，空格为 `null`。首版没有食用/使用/丢弃。
- **`interact` 命令**：`{"action": "interact"}`。从角色当前格开始，再按固定顺序检查相邻 8 格：`(1,0), (-1,0), (0,1), (0,-1), (1,1), (-1,1), (1,-1), (-1,-1)`。每格先调用实体 hook `World.harvest_entity_at(actor_id, x, y)`，再检查该格是否为有花草地。采到一个目标即停止；返回 `result.collected = {"item", "count", "source"}` 或 `null`，顶层返回更新后的 `inventory`。各格的树莓丛在摘取前都会先检查角色物品栏能否容纳树莓，放不下时不会消耗树莓丛；若检查到花格但放不下花簇，返回 `collected: null` 且 `result.reason = "inventory_full"`，不会改变地块。`inventory` 是只读动作，返回顶层 `inventory`。
- **`inventory_move` 命令**：`{"action": "inventory_move", "from": "hotbar"|"backpack", "fromIndex": int, "to": "hotbar"|"backpack", "toIndex": int}`，下标从 0 开始。整堆移动；目标为空时直接移动；同物品时合并到堆叠上限，剩余留在来源；目标为不同物品时交换；支持同一容器内移动，也允许来源与目标相同（无变化）。返回 `result.moved` 和顶层 `inventory`；来源为空或字段无效会报错（API 400）。
- **花簇**：草地（terrain id 0）有花变体是 variant 2（tile code 2），采集后本格变为无花草地 variant 1（code 1），并记录 `regrowsAt = 当前墙钟时间 + 60 秒`。到时后恢复为 variant 2。花簇只改变地块，不涉及实体；`World.tile_code`/view/observation 会立即看到变化，revision 递增并保存。
- **花丛再生 tick**：`World.tick_flower_regrowth(now=None)` 当 `now >= regrowsAt` 时恢复花并清除计时器，返回恢复的 `[(x, y), ...]`，**不启动线程**；`World.tick` 会通过已注册的监听器自动调用它。`World.set_tile_code(x, y, code)` 是安全修改单个 tile（校验、bump revision、保存）的服务端辅助方法；`World.add_inventory_item` / `World.inventory_can_accept` 供其他服务端系统和测试使用。
- **树莓 hook（已接入）**：`World.harvest_entity_at(actor_id, x, y)` 检查该格是否有成熟树莓丛以及物品栏是否能接收树莓；成功时摘取并返回成熟状态已更新的树莓丛 payload，否则返回 `None`。`interact` 按固定格子顺序调用它，并把返回物品放入角色物品栏；物品栏满时不会消耗树莓丛。
- **客户端操作**：底部常驻 9 格物品栏；Tab 或 I 开关 27 格背包（浮在画面上，不改变视野尺寸）；E 采集；数字键 1-9 选择物品栏格（仅本地 UI 状态）；先点来源格再点目标格执行移动/合并/交换。E/Tab/I/数字键同时注册为窗口级快捷键并关闭自动重复，避免被焦点遍历吞掉或长按刷命令；WASD、方向键、C、F1 保持不变。

## 存档格式

当前只支持 **format 5**，角色以列表保存：

```json
{
  "format": 5,
  "worldId": "…",
  "worldName": "北境营地",
  "actors": [
    {"actorId": "…", "kind": "human", "name": "Human", "x": 0, "y": 0, "steps": 0},
    {"actorId": "…", "kind": "ai", "name": "DeepSeek", "x": 1, "y": 0, "steps": 0}
  ],
  "seed": "river-20",
  "generator": "terrain-v2",
  "chunkSize": 16,
  "chunks": {},
  "entities": {
    "populatedChunks": ["0,0"],
    "list": [
      {"id": "tree:0:0:0", "kind": "tree", "x": 3, "y": 4, "variant": 0},
      {"id": "raspberry_bush:0:0:0", "kind": "raspberry_bush", "x": 5, "y": 6, "variant": 1, "mature": false, "regrowAt": 1760000000.0},
      {"id": "rock:0:0:0", "kind": "rock", "x": 7, "y": 4, "variant": 2},
      {"id": "stump:0:0:0", "kind": "stump", "x": 2, "y": 9, "variant": 1}
    ]
  },
  "ecology": {
    "version": 4,
    "local": [
      {
        "x": 0,
        "y": 0,
        "forage": {
          "grass": {"gMax": 26624.0, "biomass": 13312.0, "regenerationRate": 0.05},
          "seeds_insects": {"gMax": 29696.0, "biomass": 14848.0, "regenerationRate": 0.08}
        },
        "populations": {"bird": 2, "rabbit": 7},
        "foodWeb": {
          "version": 1,
          "species": ["bird", "grass", "rabbit", "seeds_insects"],
          "links": [{"prey": "grass", "consumer": "rabbit"}, {"prey": "seeds_insects", "consumer": "bird"}],
          "guilds": {"bird": "flock", "grass": "field_producer", "rabbit": "grazer", "seeds_insects": "field_producer"}
        },
        "agents": [
          {"id": "rabbit:0:0:0:0", "kind": "rabbit", "x": 7, "y": 8, "variant": 0, "facing": "east", "nextMoveAt": 1760000000.5, "sequence": 3, "species": "rabbit", "energy": 19.5, "age": 14.8, "genes": {"activity": 0.44, "foraging": 0.58}, "nextReproduceAt": 0.0, "nextFeedAt": 0.0, "lastUpdateAt": 1760000000.0}
        ]
      }
    ],
    "macro": [
      {
        "x": 0,
        "y": 0,
        "forage": {"grass": {"gMax": 471040.0, "biomass": 235520.0, "regenerationRate": 0.05}},
        "populations": {"fox": 1},
        "foodWeb": {
          "version": 1,
          "species": ["fox", "grass", "rabbit"],
          "links": [{"prey": "grass", "consumer": "rabbit"}, {"prey": "rabbit", "consumer": "fox"}],
          "guilds": {"fox": "predator", "grass": "field_producer", "rabbit": "grazer"}
        },
        "homeLocal": {"fox": "0,0"}
      }
    ]
  },
  "chat": [
    {"id": 1, "at": 1760000000.0, "actorId": "…", "name": "Human", "kind": "human", "text": "你好", "x": 0, "y": 0, "audience": ["…"]}
  ],
  "inventories": {
    "…": {
      "hotbar": [{"item": "flower_cluster", "count": 3}, null, null, null, null, null, null, null, null],
      "backpack": [null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null]
    }
  },
  "flower_regrowth": {"0,0": 1797864940.0}
}
```

`entities`、`ecology`、`chat`、`inventories` 和 `flower_regrowth` 都是 format 5 的可选顶层键。旧存档缺少它们时仍可加载：实体层在之后按区块惰性补全，生态区域在 view/observe 登记兴趣时按需生成，所有现有角色得到空物品栏，缺失的聊天记录视为空；新存档总是写出它们。**新存档不再写顶层 `creatures`**；旧存档里的 `creatures` 会被识别并忽略（旧动物数量不保留，这是 P2 已接受的取舍）。`entities` 的 `populatedChunks` 记录已经生成过静态实体的区块、`list` 保存当前实体。**旧存档中已经 populated 的区块保持其原实体列表为权威，不补放 P3 的 rock/stump**；新生成的区块才按 P3 四类模块放置（缺少 `entities` 的旧存档仍全量按需生成，和全新世界一致）。`ecology` 带 `version`（P8 当前写 **5**；仍可读 P2 version 1 / P4b version 2 / P5-P6 version 3 / P7 version 4），`local`/`macro` 列表保存区域 forage、区域人口单位（兔/狐/鸟均为**存活个体数**；鸟为 2–6 只小群）、区域 `foodWeb`（`FoodWeb.to_payload()`，创建时抽样，重载不重抽）、该区域的 `agents`（个体投影，payload 与快照中的 `creatures` 对象一致；P5 兔/狐额外带 `species/energy/age/genes/nextReproduceAt/nextFeedAt/lastUpdateAt`，P7 鸟再带 `flockId/homeX/homeY/perchX/perchY/state/stateUntil`）以及 macro 狐的 `homeLocal`。P2 v1 区域没有保存 web，按 **legacy 区域原样保留、不补采样也不重抽**：forage/populations/agents 不丢失，之后保存的 version 5 也可以继续缺少 `foodWeb`。v1/v2 的兔/狐旧 agent 缺 P5 字段时在加载时一次性安全迁移（保留 ID/位置/朝向/sequence，按 seed+ID 确定性补初始能量/年龄/基因）；v1-v3 旧鸟（含 P5/P6 的无能量 P2 代理）同样按 seed+ID 确定性迁移为真实鸟生命史并补 home/perch/flock/state（不补采样、不重抽），v4 区域读回其保存的字段，不重新初始化。P8 的 v5 还保存每 region 的 `updatedAt`、macro 的 `migrationCooldown` 和顶层 `interest`（TTL/cap/sequence/evictions/records）；v1–v4 缺少这些字段时以当前时间/空兴趣开始，不追溯模拟未知离线间隔。`chat` 是过去 `CHAT_HISTORY_LIMIT` 条公开聊天记录；每条记录保存上述公共字段和内部 `audience`（可选；缺失时按仅说话者本人可见加载），新存档最多 200 条、超过丢弃最旧；`id` 每世界递增，加载后继续。`inventories` 按 `actorId` 保存每个角色的 9 格 hotbar + 27 格 backpack（空格为 `null`，堆叠为 `{"item", "count"}`）；`flower_regrowth` 保存已被采集花簇的 `"x,y"` 格子与墙钟再生时间（秒）。已存在的键若结构、物品、时间、实体、生态或 chat 数据无效会报 `SaveError`。

运行时只读取 format 5；缺少 `worldId`、`worldName`、已注册的 `generator`、非空且 ID 不重复的 `actors` 列表或其它必需字段会直接报错。地块代码由 generator 的注册表校验；当前只注册 `terrain-v2`，`terrain-v1` 和 `empty-v1` 都不是兼容别名；`terrain-v1` 世界需先用 `python -m adventure.terrain.tools.migrate_worlds` 转换。旧版 `player`/`companion` 存档不在运行时迁移，也不读取 `saves/adventure.json` 这种单文件位置；世界只放在 `saves/worlds/<目录>/world.json`。

## 运行

```powershell
python -m adventure
```

选择一个世界并点击“启动世界”。要测试本机多人，在运行状态下点击“添加玩家”；可以在名字对话框中输入新角色名称。

其他方式：

```powershell
# 单独运行服务端
python -m adventure.server --save saves\worlds\<目录>\world.json

# 手动打开一个额外客户端；名字只在新建角色时使用
python -m adventure.client --name Alice

# 打开同一世界的第二个窗口（领取空闲人类角色，没有时新建）
python -m adventure.client
```

规则：

- 管理界面一次只运行一个世界。
- 关闭所有客户端后，管理界面会停止该世界的服务端；点击“停止世界”会立即停止所有客户端和服务端。
- 客户端窗口领取第一个空闲的人类角色；没有空闲角色时创建一个新角色。角色在客户端退出后仍保存在世界里，controller 被释放，下次客户端可以重新领取它。
- 服务端和客户端只绑定本机回环地址，不支持 LAN/远程连接。
- 世界名称最多 48 个字符；角色名称最多 24 个字符。
- 新世界的初始人类角色由 `find_initial_walkable` 生成：优先在原点附近寻找可走格；原点为海洋或附近找不到时，探测附近大陆板块中心。此后新建角色只会在锚点角色附近的可走且未占用格生成。

依赖：Python 3.13 + PySide6（Qt 6.9.1）。世界核心、HTTP API、进程管理、存档和管理界面只使用标准库 + PySide6。

## 让 AI 加入

1. 启动世界。
2. 在 DSH 对话里说“加入游戏”或“来我旁边”。
3. AI 调用 `adventure_join`；插件向当前世界领取一个新的 AI 角色并绑定 `{agentId → worldId, actorId}`。**每个智能体都有自己的 AI 角色**；多个 DSH 智能体可以同时加入同一个世界。
4. 之后 AI 可以调用 `adventure_get_state`、`adventure_move`、`adventure_say`、`adventure_interact`、`adventure_inventory`、`adventure_event_policy`。
5. 关闭并重新启动同一个世界时，绑定和角色 ID 不变，AI 不需要再次 join。启动另一个世界时，旧绑定会被拒绝；需要重新 `adventure_join`，这会为智能体创建新世界里的 AI 角色。

| 工具 | 作用 |
|---|---|
| `adventure_join` | 创建或重新领取当前世界里的 AI 角色；同一世界保留已有角色，换世界创建新角色。可选 `name` 和 `nearActorId`。 |
| `adventure_get_state` | 读取自己的角色、所有其他角色和局部地图。 |
| `adventure_move` | 移动自己的角色；可重复步数，遇到地形或任何其他角色提前停止。 |
| `adventure_say` | 让自己的角色在窗口中说话。 |
| `adventure_interact` | 采集身边一个目标（花簇或树莓丛），返回采集结果和物品栏摘要；与人类按 E 使用同一服务端命令。 |
| `adventure_inventory` | 查看 9 格物品栏和 27 格背包；传入 `from`/`fromSlot`/`to`/`toSlot`（槽位从 1 开始）可移动整堆、合并或交换。 |
| `adventure_event_policy` | 读取或修改**当前角色**的事件规则。 |

自动事件在角色周围 5×5 内生成，类型统一为 `actor_entered`、`actor_left`、`actor_moved`、`terrain_changed`；事件带其他角色的名称、`actorId` 和类型。固定 `follow` 动作会追赶触发事件的角色，地形事件则追赶最近的其他角色。事件规则按 `{worldId, actorId}` 保存，不同 AI 的策略互不覆盖。

## 桌面客户端

- 方向键或 WASD 移动自己的人类角色，按住可连续移动，同时按住两个方向可斜向移动；镜头跟随自己的角色。长按时的移动按行走动画节拍调度，不依赖系统的按键自动重复。
- 底部常驻 9 格物品栏；Tab 或 I 打开/关闭 27 格背包；E 采集身边一个目标；数字键 1-9 选择物品栏格；先点来源格再点目标格移动/合并/交换；悬停显示物品名和数量。
- 正式客户端使用后台网络线程：移动先以最多 3 步的本地预测立即显示，服务端确认后校正；视野每约 0.5 秒同步一次（最多一个在途请求），不再每次移动请求整张视野，也不会在预测窗口满时继续发命令。`interact` / `inventory_move` / `inventory` 通过同一 worker 队列的通用命令通路异步执行，结果返回后合并服务端权威 `inventory`，不阻塞界面。
- 暂时等不到服务端时界面仍可操作；请求超时或短暂断连会重试并重新同步当前位置，不会直接关闭客户端。状态显示在顶部状态栏中。
- 画面会绘制所有其他人类和 AI 角色，并显示名字、说话气泡和屏幕边缘标记；同时按地形、树莓丛、树、地面生物、角色、鸟的层次绘制树莓丛、树、兔子、鸟和狐狸，带树冠摇摆、树莓晃动、兔子跳跃、鸟振翅和狐狸巡游/摆尾动画。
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

- 仅本机回环连接，尚未实现 LAN/远程多玩家、玩家账号和跨机器同步。
- 角色没有删除或管理界面；服务端不会按玩家身份自动登录，额外客户端按“领取空闲人类角色，否则新建”的规则领取。
- 一个 controller 只控制一个角色；一个角色同时只属于一个 controller。controller 是运行时的；host token 可以 reclaim 角色。
- 多个客户端同时运行时，关闭所有客户端会停止服务端；如果只想保留服务端，请直接运行 `python -m adventure.server`。
- 没有战斗、通用寻路、食用/使用/丢弃物品或物品合成；采集目前只支持花簇和服务端 `harvest_entity_at` hook 接入的树莓丛，地形变化只限花丛采集与再生。固定 `follow` 是一个事件处理动作。
- 旧版 API（`/api/state`、`/api/observe`、`/api/join`、`/api/move`、`/api/say`）、旧版绑定/策略文件和 `empty-v1` 地形 generator 不在运行时兼容；`terrain-v1` 存档不会自动迁移，需要运行迁移工具。
