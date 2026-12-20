# 代码组织：管理者与被管理者

这份文档说明冒险游戏核心（`adventure/`）的对象划分。目标是让世界状态、游戏规则和持久化各自有明确归属，而不是继续把所有职责堆进一个 `World` 类。

## 两条规则

1. **管理者用组合。** 管理者通过持有其他管理者或对象完成工作，不继承被管理者，也不通过一个“万能 Manager 基类”互相继承。
2. **被管理者用接口加继承树。** 被管理者实现 `ManagedObject` 接口；需要共享状态或行为时，从共同的基类继承。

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

GameApiServer / PySide6 UI ── use ── World
```

### 被管理者

- `ManagedObject` 定义两个核心契约：`kind` 和 `to_dict()`。它不负责保存、加锁或调度。
- `Chunk` 直接实现 `ManagedObject`，保存固定大小的瓦片数据。
- `Actor` 继承 `ManagedObject`，提供位置、步数、整数校验等共同行为；`Human` 和 `Companion` 再各自实现 `kind` 和持久化形状。
- 被管理者是不可变的：移动通过管理器调用 `dataclasses.replace` 生成新状态，能避免两个管理者同时修改同一个对象。

### 管理者

- `ChunkManager` 拥有区块映射，负责按种子懒惰生成区块、批量补齐和返回可走性探测。它不知道角色、存档或界面。
- `ActorManager` 拥有 `Human` 和可选的 `Companion`，负责移动、碰撞、生成同伴和语音生命周期。它只通过 `TerrainProbe` 接口访问地形，并用 `MoveOutcome` / `JoinOutcome` 回报是否移动、被什么阻挡以及新增了多少区块。
- `World` 是顶层管理者：组合上述两个管理者，统一处理锁、`revision`、存档读写和 `api_snapshot`。它不直接生成区块或修改角色坐标。
- `GameApiServer`、UI 和存档只通过 `World` 的稳定接口访问世界；它们不需要知道被管理者是谁。

## 文件位置

| 文件 | 内容 |
|---|---|
| [`managed.py`](managed.py) | `ManagedObject` 接口 |
| [`terrain.py`](terrain.py) | 地形编码、`Chunk`、区块生成、`ChunkManager` |
| [`actors.py`](actors.py) | `Actor` / `Human` / `Companion`、`ActorManager`、`TerrainProbe`、移动结果 |
| [`world.py`](world.py) | `World` 协调者、存档、本地 API 快照；兼容性 re-export |
| [`seeds.py`](seeds.py) | 种子规范化和哈希 |
| [`errors.py`](errors.py) | 核心异常类型 |
| [`validation.py`](validation.py) | 共享整数校验 |

`adventure.world` 继续导出旧的 `World`、`Companion`、`Chunk`、`CHUNK_SIZE`、`seed_value` 等名字，避免让现有调用方因为内部拆分而改 import；新的代码可以直接从对应模块导入接口和类型。

## 扩展方式

- 新增一个被管理者：实现 `ManagedObject`，或从 `Actor` 继承。让它只描述自己的状态和行为。
- 新增一类管理职责：写一个只知道接口的管理者，由它持有被管理者；不要把职责继续塞进 `Actor`，也不要让管理者继承 `Actor`。
- 需要新的管理器能力时，把它组合进 `World`，由 `World` 处理跨管理器的锁、版本、保存和对外快照。
- 跨模块依赖优先声明成小接口（例如 `TerrainProbe`），实现类在组合根（`World`）注入。

## 界面动画

`ui.py` 的 `_ActorMotion` 只保存显示位置、缓动时间和步态相位，不修改 `World`。`GameCanvas` 以官方位置为目标，让镜头跟随人类的显示位置、让同伴的相对位置平滑移动；碰撞、存档、API 和事件仍以 `World` 的即时状态为准。动画结束后重绘计时器自动停止，隐藏窗口时重置显示位置。

## 不变的部分

这次重构保持以下外部契约不变：

- 存档仍为 `format 2`（仍可读取 `format 1`）和相同的 JSON 结构。
- `adventure.world.World` 的公开方法、兼容属性（`x`、`y`、`steps`、`companion`、`chunks`、`seed` 等）继续可用。
- 本地 HTTP API 的状态字段和插件工具的输出不变。
- UI 与 API 不需要知道内部管理器的实现。

DSH 插件端已经有自己的接口/适配器层（`game-service.js` 定义工具依赖的契约，`adventure-http-service.js` 实现它，watcher 通过构造函数组合 service）。本次重构没有改动插件代码，以免把 Python 核心的对象模型和 Node 侧的传输层耦合在一起。
