# 代码组织：管理者 / 被管理者与进程边界

这份文档说明冒险世界（`adventure/`）的对象划分和进程边界。目标是让世界状态、游戏规则、持久化、网络传输和进程生命周期各有明确归属，而不是继续把所有职责堆进一个 `World` 类或一个窗口进程。

## 三条规则

1. **管理者用组合。** 管理者通过持有其他管理者或子进程完成工作，不继承被管理者，也不通过一个“万能 Manager 基类”互相继承。
2. **被管理者用接口加继承树。** 被管理者实现 `ManagedObject` 接口；需要共享状态或行为时，从共同的基类继承。
3. **只有服务端写世界。** 管理界面只发现存档和调度进程，客户端只读快照和发送输入；需要改变世界的请求都进入服务端持有的 `World`。

## 结构

```text
ManagedObject (interface)
├── Chunk
└── Actor (abstract)
    ├── Human
    └── Companion

World (manager)
├── ChunkManager ── owns ── Chunk
└── ActorManager ── owns ── Human / Companion
     └── composes ── TerrainProbe (implemented by ChunkManager)

WorldCatalog (manager) ── owns ── WorldSummary (read-only listing model)

WorldListWindow (Qt view) ── uses ── WorldCatalog
                           └─ starts/stops ── LocalGameSession (manager)
                                                  ├── server subprocess: World + GameApiServer
                                                  └── client subprocess: RemoteWorld + PySide6 UI

RemoteWorld (client-side proxy) ── HTTP /api/client/* ── GameApiServer
AI plugin ── HTTP /api/* (v2) ── GameApiServer
```

### 被管理者

- `ManagedObject` 定义两个核心契约：`kind` 和 `to_dict()`。它不负责保存、加锁或调度。
- `Chunk` 直接实现 `ManagedObject`，保存固定大小的瓦片数据。
- `Actor` 继承 `ManagedObject`，提供位置、步数、整数校验等共同行为；`Human` 和 `Companion` 再各自实现 `kind` 和持久化形状。
- 被管理者是不可变的：移动通过管理器调用 `dataclasses.replace` 生成新状态，能避免两个管理者同时修改同一个对象。

### 世界管理者

- `ChunkManager` 拥有区块映射，负责按种子懒惰生成区块、批量补齐和返回可走性探测。它不知道角色、存档或界面。
- `ActorManager` 拥有 `Human` 和可选的 `Companion`，负责移动、碰撞、生成同伴和语音生命周期。它只通过 `TerrainProbe` 接口访问地形，并用 `MoveOutcome` / `JoinOutcome` 回报是否移动、被什么阻挡以及新增了多少区块。
- `World` 是顶层世界管理者：组合上述两个管理者，统一处理锁、`revision`、存档读写、AI 快照和客户端快照。它不直接生成区块或修改角色坐标；所有公开修改入口（例如 `move_player_result`）都在锁内委托给 `ActorManager`。
- 存档格式 3 在外层增加 `name`；世界名称只属于 `World`，不进入任何被管理者。

### 进程管理者

- `WorldCatalog` 是存档目录的管理者：扫描 `saves/worlds/*/world.json` 和旧单存档 `saves/adventure.json`，生成只读的 `WorldSummary` 列表，负责创建目录式世界和删除世界。它不导入 Qt，也不启动进程。
- `WorldSummary` 是列表视图模型。读取损坏存档时不会抛异常中断列表，而是返回带 `error` 的条目；管理界面据此禁止启动但允许删除。
- `LocalGameSession` 是进程管理者：启动服务端、等待会话发现文件、启动客户端、轮询两个子进程，并在需要时终止客户端和请求服务端正常关闭。它不导入 Qt。进程的日志、参数和 `--stop-server-on-exit` 约定集中在这一层，Qt 窗口只调用 `start/poll/stop/read_log`。
- `WorldListWindow` 是管理界面的 Qt 视图：只调用 `WorldCatalog` 和 `LocalGameSession`。它不打开任何 `World`，因此“选中世界后才启动服务端/客户端”是实际的结构约束，而不是只在界面里隐藏按钮。

### 服务端和客户端

- 产品路径中，**服务端进程**是唯一构造 `World` 并持有可变状态的进程。`server.py` 负责加载存档、创建 `GameApiServer` 和等待停服信号；`GameApiServer` 是 HTTP 传输层，不含世界规则。
- **客户端进程**构造 `RemoteWorld`，它是 UI 所需接口的远端代理：`name/seed/x/y/steps/revision/chunk_count/save_path`、`companion`、`tile_code`、`ensure_view/sync_view`、`move_player`、`active_companion_speech`。客户端不导入或实例化 `World`。
- 客户端每次移动通过 `POST /api/client/move` 让服务端执行；每次约 120ms 轮询通过 `GET /api/client/state` 刷新以人类为中心的视口、双方位置、气泡和 revision。服务端多返回视口边缘两格，供行走动画的分数镜头使用；客户端把这些瓦片缓存在 `RemoteWorld` 中，绘制线程不直接发 HTTP。
- 桌面客户端测试和离屏截图仍可把一个本地 `World` 直接传入 `MainWindow`（`MainWindow` 只要求同样的鸭子类型接口）；产品进程路径始终使用 `RemoteWorld`。`persist_on_close` 决定本地测试窗口是否直接保存；远端客户端不会直接写存档。

## 协议边界

- **AI API v2** 保持不变：`/api/state`、`/api/observe`、`/api/join`、`/api/move`、`/api/say`。这是 DSH 插件依赖的协议；本次只在这个边界外扩充传输，不改变它的字段或事件语义。
- **桌面客户端协议 v1** 使用 `/api/client/state`、`/api/client/move`；`clientApiVersion` 和 `capabilities` 写入会话发现文件，便于客户端在版本不匹配时清晰失败。
- **管理操作**：`POST /api/shutdown` 只有在宿主传入 `shutdown_callback` 时可用。`server.py` 传入的回调只唤醒自己的主线程；主线程随后停止 HTTP 服务、保存世界并移除会话文件。客户端只有移动人类的接口，没有直接保存或替换世界的接口。
- 两个协议共享一个随机 token 和本机回环端口。服务端写 `saves/session.json`；管理界面用它等待服务端就绪，客户端和 DSH 插件也用它发现服务端。关闭服务端后该文件被移除。
- `LocalGameSession` 启动客户端时传入 `--stop-server-on-exit`。因此由管理界面拉起的客户端关闭后会发送 `/api/shutdown`；管理界面同时监控两个进程，在自己关闭或用户点“停止世界”时兜底终止并保存。

## 文件位置

| 文件 | 内容 |
|---|---|
| [`managed.py`](managed.py) | `ManagedObject` 接口 |
| [`terrain.py`](terrain.py) | 地形编码、`Chunk`、区块生成、`ChunkManager` |
| [`actors.py`](actors.py) | `Actor` / `Human` / `Companion`、`ActorManager`、`TerrainProbe`、移动结果 |
| [`errors.py`](errors.py) | 核心异常类型 |
| [`seeds.py`](seeds.py) | 种子规范化和哈希 |
| [`validation.py`](validation.py) | 共享整数校验 |
| [`world.py`](world.py) | `World` 协调者、存档 format 3、AI/客户端快照；兼容性 re-export |
| [`world_store.py`](world_store.py) | `WorldSummary`、`WorldCatalog`（世界发现/创建/删除） |
| [`api.py`](api.py) | AI API v2、客户端协议 v1、停服回调、会话 token 文件 |
| [`server.py`](server.py) | 独立服务端进程入口 |
| [`client.py`](client.py) | `RemoteWorld`、会话读取、客户端进程入口 |
| [`processes.py`](processes.py) | `LocalGameSession`，管理服务端/客户端子进程 |
| [`launcher.py`](launcher.py) | 世界列表和进程控制管理界面 |
| [`ui.py`](ui.py) | PySide6 游戏客户端窗口与动画 |

`adventure.world` 继续导出旧的 `World`、`Companion`、`Chunk`、`CHUNK_SIZE`、`seed_value` 等名字，避免让现有调用方因为内部拆分而改 import；新的代码可以直接从对应模块导入接口和类型。

## 扩展方式

- 新增一个被管理者：实现 `ManagedObject`，或从 `Actor` 继承。让它只描述自己的状态和行为。
- 新增一类管理职责：写一个只知道接口的管理者，由它持有被管理者；不要把职责继续塞进 `Actor`，也不要让管理者继承 `Actor`。
- 需要新的管理器能力时，把它组合进 `World`，由 `World` 处理跨管理器的锁、版本、保存和对外快照。
- 需要新的桌面客户端数据时，优先扩展 `/api/client/*` 的快照和 `RemoteWorld` 的读取模型；只有改变世界规则/权限的请求才进入服务端写入口。
- 需要新的进程管理能力时，放进 `LocalGameSession`，并让 Qt 视图只依赖它的公开方法。
- 跨模块依赖优先声明成小接口（例如 `TerrainProbe`），实现类在组合根（`World`）注入。

## 界面动画

`ui.py` 的 `_ActorMotion` 只保存显示位置、缓动时间和步态相位，不修改服务端状态或本地只读快照。`GameCanvas` 以官方位置为目标，让镜头跟随人类的显示位置、让同伴的相对位置平滑移动；碰撞、存档、API 和事件仍以服务端立即状态为准。动画结束后重绘计时器自动停止，隐藏窗口时重置显示位置。客户端现在从 `RemoteWorld` 的缓存瓦片绘制，而不是在 paint 事件中读取 `World`。

## 边界和兼容性

- 存档：当前写 format 3，可读 format 1/2/3；旧格式没有 `name` 时使用种子作为显示名。生成器版本不兼容会直接报错。
- 本地核心/测试：`World.create/load/open_or_create`、`move_player`（仍返回 bool）和 `move_player_result`（返回完整 `MoveOutcome`）都保留；`api_snapshot` 和紧凑 `observation_snapshot` 的行为不变。
- 插件：`@local/yam-adventure` 仍连接 AI API v2；服务端会话文件新增的 `clientApiVersion`、`name` 和 capabilities 不改变插件读取的字段。插件不需要知道世界列表和桌面客户端的实现。
- 桌面窗口：新建世界已经移到管理界面；游戏客户端不再直接持有世界或启动 AI 接口。窗口仍可作为离屏测试夹具接收本地 `World`。

## 插件侧

DSH 插件也按同样的思路组织，传输、事件循环和策略彼此独立：

- `AdventureHttpService` 实现 `GameService` 契约；工具和 watcher 只依赖 `getState`、`move`、`say`、可选的 `observe` 等方法。
- `AdventureNeighborhoodWatcher` 负责轮询/长轮询和 5×5 快照；API v2 的紧凑观察与 revision 游标在这里消费，API v1 自动回退。
- `AdventureEventDispatcher` 组合事件分类、策略决策和固定动作：`say`/`follow` 由插件直接执行，只有策略选择 `notify` 的事件才交给绑定 Agent。
- 系统提示词、事件规则和动作表都是插件运行时的独立输入；规则可以通过 `adventure_event_policy` 修改，不需要改变游戏核心或事件监听循环。

游戏服务端通过 `World` 的条件变量在 revision 变化时唤醒 `/api/observe` 长轮询；客户端使用独立的 `/api/client/*` 路由。Python 核心、Node 插件和桌面客户端只通过版本化 HTTP 契约耦合。
