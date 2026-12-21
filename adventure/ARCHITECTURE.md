# 代码组织：通用角色、控制者与进程边界

这份文档说明 `adventure/` 的对象划分和进程边界。目标是让世界状态、角色规则、控制权、持久化、网络传输和进程生命周期各有明确归属，不保留历史协议或旧存档的兼容分支。

## 六条规则

1. **管理者用组合。** 管理者持有其他管理者或子进程。
2. **角色是通用对象。** 角色用稳定的 `actorId` 寻址；`kind` 只是 `human` / `ai` 描述性元数据，移动、碰撞、说话和生成走同一套操作。世界没有 `primaryActor` 之类的特殊角色。
3. **控制权是独立的运行时资源。** 人类客户端和 AI 智能体都通过 controller 获得 actor token；服务端按 controller 授权，不靠“这个角色是人类还是 AI”判断权限。
4. **只有服务端写世界。** 客户端和插件只通过 HTTP 命令改变世界；管理界面只发现存档和调度进程。
5. **身份跟着世界，不跟着服务端进程。** 存档有稳定的 `worldId`；每个 AI 绑定到 `{worldId, actorId}`。同一世界重启可以续接，换世界必须重新 join。
6. **地形模块只给条件和局部生成，裁决在生成器。** 模块不直接写区块；生成器算区块组成，再让胜出模块决定该地形的变体。

## 结构

```text
World (manager)
├── ChunkManager ── owns ── Chunk
│    └── composes ── ChunkGenerator
│         ├── GeneratorSpec + TerrainRegistry
│         └── TerrainModule: grass, river
└── ActorManager ── owns ── Actor (human / ai)
     └── composes ── TerrainProbe (ChunkManager)

ControllerManager ── runtime actor claims + tokens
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
- `Actor` 实现 `ManagedObject`，是所有角色的唯一类型：`actorId`、`kind`、`name`、`x`、`y`、`steps`。`to_dict()` 写 `actorId`/`kind`/`name`/`x`/`y`/`steps`。
- `ActorManager` 拥有角色映射和运行时说话状态。`move(actor_id, dx, dy, steps)` 对任何角色执行相同的碰撞/地形规则，并返回 `MoveOutcome(actor, moved, blocked, generated)`；`blocked` 是结构化的 `BlockedBy(actor|terrain, actorId, name)`。
- `ActorManager.spawn(kind, name, actor_id?, anchor_actor_id?)` 在锚点角色（默认第一个角色）附近寻找未占用且可走的格子；不覆盖已有角色。
- `World` 组合地形和角色管理者，处理锁、revision、保存和新 API 快照。新世界通过 `ChunkManager.find_walkable_near` 在原点附近放置初始人类角色；`World` 不保存“主角色”状态，也没有 `human`、`companion` 或 `move_player` 分支。
- `World.apply_command(actor_id, command)` 是唯一写角色状态的入口，当前支持 `move` 和 `say`。命令返回结构化的结果、生成区块数和 revision；保存与 revision 更新在锁内完成。
- `ControllerManager` 持有运行时 controller：`controllerId`、随机 token、`actorId`、kind、创建时间和最近活动时间。`claim` 支持显式 actor 恢复、`reuse` 领取第一个空闲同类型角色、创建新角色、强制 reclaim 和改名，并用 TTL 判断过期 controller。
- controller token 只可读取/命令自己的角色；host token 可以读取任意世界视图和创建 controller，但不能直接命令角色。

## 地形生成

地形代码集中在 [`terrain/`](terrain/) 包；生成器、注册表、外观和模块放在同一目录。

- `TerrainModule` 的接口是 `chunk_weight(ctx)`、`cell_weight(ctx, x, y)` 和 `generate(ctx, x, y)`；`TerrainSpec` 带 `id`、`key`、`name`、`walkable`、`variants`、`integrity`。
- 每个模块的区块基础权重 `B_i` 只依赖世界种子、坐标和模块自己的确定性噪声条件。区块使用 5×5 个世界坐标采样点。
- 整体性：8 个邻接区块（正交权重 1，对角 0.5）先按各自基础权重归一化，再求加权平均 `I_i`；`w_i = B_i * (1 + integrity_i * (2*I_i - 1))`。邻接区块只计算基础权重，不读取实际区块，也不递归应用整体性。
- 相合性：generator 持有对称矩阵 `C_ij`；对基础权重为正的地形，`v_i = w_i + k_compat * Σ(w_j * C_ij)`，之后归一化并丢弃低于 `min_share` 的项。
- 每个单元格在组成内按 `share_i * cell_weight_i(x, y)` 做确定性加权选择，再只调用胜出模块的 `generate` 取得变体。
- 变体完全归模块所有；草地仍用花朵、草叶、石头等 4 个变体，河流内部也有 4 个水面变体。变体不参与整体性、相合性或区块组成。
- 当前 `terrain-v1` 注册草地（id 0，可走，integrity 0.20）和河流（id 1，不可走，integrity 0.75，相合性 `C(草地, 河流)=0.90`）。河流使用低频 fBm 的 0.5 等值线；用线性插值保持等值线处的梯度，再由世界坐标梯度的倒数估计到河道的距离，形成约 6 格宽的连续河道。
- tile 编码仍为 `terrain_id * 16 + variant`。`TerrainRegistry` 负责 `encode/decode`、变体范围校验、可走性和名称；`ChunkManager` 在加载、`put_chunk` 和生成时校验。
- `terrain/appearance.py` 只保存与 Qt 无关的显示元数据。UI 按 `generator` 和 `terrain_id` 构建 pixmap，不认识任何地形规则。

## 进程管理者

- `WorldCatalog` 只扫描 `saves/worlds/*/world.json`，生成 `WorldSummary`：角色总数、人类/AI 数量、区块数、更新时间等。
- `LocalGameSession` 管理一个服务端和零到多个客户端。`start()` 启动服务端和第一个客户端；`start_client(name)` 为管理界面的“添加玩家”启动额外客户端。客户端不各自请求停服；`stop()` 负责终止所有客户端并请求服务端保存退出。Windows 冻结构建用 `taskkill /T` 清理整棵进程树。
- `Client` 先用 host token 调用 `/api/controllers`，以 `{kind: "human", reuse: true}` 领取第一个空闲人类角色（没有则新建），再以自己的 controller token 读取视野和发送命令；退出时释放 controller。多个客户端可以同时领取不同角色。
- `WorldListWindow` 展示世界列表、启动/停止世界、添加玩家；它不打开世界，只调用 `WorldCatalog` 和 `LocalGameSession`。

## 服务端和 API v3

- **`GET /api/world`**：世界元数据、`worldId`、`worldName` 和全部角色。
- **`GET /api/world/view?center=&width=&height=`**：以 center 角色为中心的完整视野和全部角色。
- **`GET /api/world/observe?center=&radius=&since=&waitMs=`**：紧凑观察，支持 revision 长轮询。
- **`POST /api/controllers`**：host token 创建 controller。请求字段为 `kind`、`actorId`、`reuse`、`name`、`spawnNearActorId`、`rename`、`force`；返回 controller token。
- **`POST /api/controllers/release`**：controller token 释放自身。
- **`POST /api/actors/<actorId>/commands`**：controller 对自己的角色执行统一命令。
- **`POST /api/shutdown`**：只有 host token 且宿主传入回调时可用。
- host token 来自会话文件；controller token 由服务端发放并只在进程内保存。服务端校验 `X-Adventure-World` 时先于任何状态读写，返回 `409 WORLD_MISMATCH`。
- 控制权检查在 API 层完成；`World` 只处理 actorId 对应的命令。没有旧版的专门路由。
- AI 插件用 host token 读取观察（`observe` 不发世界头，以便检测切换），用 controller token 执行工具和固定动作；controller 过期或服务端重启时，适配器用 host token 重新认领同一 actor。

## 快照和事件

- `World.view_snapshot(center, width, height)` 返回 `worldId`、`worldName`、`generator`、`selfActorId`、`self`、全部 `actors` 和以该角色为中心的 `view`；`World.observation_snapshot(center, radius)` 返回同样的世界/角色信息、`generator` 和 `area`。`self` 为 `null` 表示绑定角色在当前世界不存在。
- 桌面 UI 只依赖 `RemoteWorld`（claim 后拥有 `actor_id`、`self_actor`、`actors`、`view`），不打开 `World`；`refresh_view(width, height)` 更新状态，`command(command)` 发送通用命令。
- AI watcher 以自己 actor 的位置为中心比较 5×5 地形和所有其他 actor。事件类型是 `actor_entered`、`actor_left`、`actor_moved`、`terrain_changed`；角色事件携带 name/kind/actorId。
- 每个 AI 绑定有自己的 watcher、dispatcher 和策略。切换世界时 watcher 清基线、清排队通知；同世界重启时保留绑定并续接。`follow` 追赶事件涉及的 actor，地形事件追赶最近的 actor。

## 存档

- 当前只写、只读 **format 5**：`worldId`、`worldName`、`generator`、`actors` 列表、`chunks`、时间戳。
- 格式 5 要求 `worldId`、`worldName`、已注册的 `generator`、非空且 ID 不重复的 actor 列表；字段无效会抛 `SaveError`。
- 运行时不为旧格式（`player`/`companion`）提供读取或迁移分支，也不扫描 `saves/adventure.json`；旧数据需要先单独转换。
- 当前只注册 `terrain-v1`；未知 generator、`empty-v1`、超出当前 generator 变体范围的 tile code 都直接报错。不做跨 generator 兼容。

## 插件侧

- `AdventureHttpService` 实现共享服务：世界/控制器 claim、host 读取、controller 命令和 token 刷新。`bindAdventureService(service, {worldId, actorId})` 把服务收窄到一个角色。
- 绑定文件 v3 是 `{version, bindings: { agentId: { worldId, actorId } }}`，支持多个 AI 智能体。读取时要求 version 3 和 map 结构；其他结构按无效文件处理。
- 插件为每个绑定创建独立 watcher、dispatcher、bound service 和策略；事件策略库 v2 以 `worldId/actorId` 为键保存。
- 工具通过 `getBinding` 要求绑定，通过 `getServiceFor` 获取 actor-bound 适配器；`adventure_join` 负责创建或 reclaim 自己的 actor。注册到 DSH 的仍是五个 `adventure_*` 工具。
- 每智能体的系统提示词会显示当前绑定和该角色策略；未绑定的智能体不会收到提示词或自动事件。
- 绑定文件、策略库、watcher 和 controller token 都不写入游戏存档；host token 和 controller token 只在本地。

## 文件位置

| 文件 | 内容 |
|---|---|
| [`actors.py`](actors.py) | `Actor`、`ActorManager`、`BlockedBy`、`MoveOutcome`、`SpawnOutcome` |
| [`controllers.py`](controllers.py) | 运行时 controller 注册、actor claim 和 TTL |
| [`terrain/`](terrain/) | `ChunkGenerator`、模块接口/注册表、草地与河流、外观元数据 |
| [`world.py`](world.py) | `World`、format 5、通用命令、view/observe 快照 |
| [`api.py`](api.py) | API v3、host/controller 权限、会话文件 |
| [`client.py`](client.py) | `RemoteWorld`、controller 加入/释放、本地客户端入口 |
| [`processes.py`](processes.py) | 服务端和多客户端进程管理、冻结构建、进程树关闭 |
| [`launcher.py`](launcher.py) | 世界列表、启动/停止、添加本机玩家 |
| [`ui.py`](ui.py) | PySide6 多角色画面、输入、动画和 HUD |
| [`paths.py`](paths.py) | 源码/冻结版本数据路径 |
| [`world_store.py`](world_store.py) | 世界目录和摘要 |
| [`entrypoint.py`](entrypoint.py) | 单文件 exe 的 manager/server/client 分发 |
| [`tests/`](tests/) | 多角色核心、API、客户端、UI、进程测试 |
| [`../packaging/`](../packaging/) | PyInstaller 和 MSIX 资源 |
| [`../adventure-plugin/`](../adventure-plugin/README.md) | DSH 多智能体角色插件 |
