# 冒险角色控制（Adventure actor controller）

这个 DSH Host 插件让一个或多个 AI 智能体分别控制自己的 AI **角色**加入本机的冒险游戏世界。世界可以同时包含多个真人和多个 AI 角色；人类客户端和 AI 智能体使用同一套角色命令接口，只是取 controller token 的方式不同。

插件当前提供：

- **多智能体绑定**：每个智能体绑定到 `{worldId, actorId}`。同一世界重启后自动 reclaim 自己的角色；切换世界后其他工具会被拒绝，直到 `adventure_join` 加入当前世界。
- **通用角色操作**：读取状态、移动、说话、采集和整理物品栏都通过服务端统一的 actor 命令路由；不再有“AI 专用移动”和“人类专用移动”两套角色规则。AI 和人类角色一样拥有 9 格物品栏和 27 格背包。
- **事件分级与固定处理**：按角色 5×5 附近的其他角色和地形变化生成事件；每个绑定有独立事件策略，可执行固定 `say` / `follow` 而不唤醒模型。
- **紧凑事件通知**：事件带世界名、`worldId`、revision、其他角色的 `actorId`/名称/类型，不附完整地图；地图仍由 `adventure_get_state` 按需提供。
- **API v3 长轮询**：`/api/world/observe` 返回紧凑观察；watcher 用 host token 读取，用于发现世界切换。

## 使用

1. 在仓库根目录打开管理界面：

   ```powershell
   python -m adventure
   ```

   选择一个世界并点击“启动世界”。服务端会先生成 `saves/session.json`，再打开第一个客户端；客户端领取世界中第一个空闲的人类角色。

2. 在这个 DSH 会话里让 AI 加入，例如说“加入游戏”或“来我旁边”。AI 调用 `adventure_join` 后，插件为它创建 AI 角色并绑定。
3. 如果希望多个 AI 同时在场，让另一个 DSH 智能体也调用 `adventure_join`。每个智能体会得到一个独立 AI 角色；也可以在 `nearActorId` 中指定出生在哪个角色旁边。
4. 人类玩家可以在管理界面点击“添加玩家”打开更多本机客户端窗口。每个窗口会领取一个人类角色。
5. 关闭并重新启动同一个世界时，旧绑定和角色 ID 不变，AI 不需要再次 join。如果管理界面启动的是另一个世界，旧绑定会被拒绝；重新调用 `adventure_join` 会在新世界创建 AI 角色。

绑定文件只接受当前 version 3 的 map 结构；其它版本或结构按无效文件处理，需要重新 `adventure_join`。

## 工具

| 工具 | 作用 |
|---|---|
| `adventure_join` | 创建或 reclaim 当前世界里的 AI 角色，并绑定当前智能体。同一世界已有自己的角色时复用；换世界创建新角色。可选 `name`、`nearActorId`。返回状态含局部地图、图例和可见实体/生物摘要。 |
| `adventure_get_state` | 读取自己的角色、世界中所有其他角色、方向/距离和局部地图；地图含树/树莓丛/兔/鸟/狐等标记、legend 和优先级，并附带可见实体/生物的计数、每种最近项与按距离排序的详情。 |
| `adventure_move` | 移动自己的角色。`dx`、`dy` 为 -1/0/1，`steps` 为 1–30；遇到地形或任何其他角色提前停下。返回状态同样含地图 legend 与可见实体/生物摘要。 |
| `adventure_say` | 让自己的角色在窗口里显示一条对话气泡。最多 160 个字符。 |
| `adventure_interact` | 采集身边一个目标：与人类按 E 相同，从当前格开始按固定顺序检查相邻 8 格，采到第一个可用的花簇或树莓丛。返回采集结果（`item`/`count`/`source`）和物品栏摘要。 |
| `adventure_inventory` | 查看自己的 9 格物品栏和 27 格背包；传入 `from`、`fromSlot`、`to`、`toSlot`（槽位从 1 开始，hotbar 1–9、backpack 1–27）可移动整堆：同物品合并到堆叠上限，不同物品交换，剩余留在来源。不带参数时只查看。 |
| `adventure_event_policy` | 读取或修改**当前绑定角色**的事件等级、唤醒阈值、固定 `say`/`follow` 动作和冷却时间。每个角色独立保存。 |

人类和 AI 的移动使用同一套命令语义；区别只在人类只从方向键发出单步四向命令，AI 可以通过 `steps` 尝试多格。所有角色都不能进入其他角色所在格。

### 本地地图与可见实体/生物

`adventure_get_state`、`adventure_join` 和 `adventure_move` 返回的 state 都带局部地图；服务端在 state 顶层提供 `entities` / `creatures` 时，插件会画出并列出它们（旧服务端缺失这两个数组时仍可正常输出地图）。

- 图例：`A=you, H=other human, C=other AI, .=walkable, #=blocked, T=tree, B=raspberry bush (mature), b=raspberry bush (immature), r=rabbit, v=bird, f=fox, E=unknown entity, ?=unknown creature`。
- 一格多对象时只画一个 glyph，优先级：`A > H > C > T > B > b > f > r > v > E > ?`。所有重叠对象仍会出现在详情列表里。
- 地图上方的 `Visible entities & creatures` 段包含：按 kind 计数、每种 kind 的最近一项（坐标、`dx`/`dy`、切比雪夫距离、可用的 id），以及按距离从近到远排序的逐对象详情。树莓丛标为 `raspberry_bush (mature)` 或 `(immature)`，未成熟时带 `regrowAt`；未知/未来 kind 分别降级为 `E` / `?` 并保留原 kind 名称。
- 为避免 `move` 等结果过长：详情最多 16 条、最近 kind 与计数各最多 8 种；被省略的数量会明确写出（如 `showing 16 of 30, 14 more omitted`）。自动事件不因实体/生物移动而额外唤醒。
- 未知/未来 kind 不会报错：实体画 `E`、生物画 `?`，并在计数、最近项和详情里保留原 kind 名称。

## 绑定与 controller

- host token 来自会话文件，只用于读取世界、领取 controller 和停服。
- 每个 AI 绑定有自己的 controller token。工具、移动和固定动作会在 token 过期或服务端重启后，用 host token 重新认领同一个 `actorId`。
- 绑定文件是 `adventure-plugin/data/binding.json`：

  ```json
  {
    "version": 3,
    "bindings": {
      "agent-id": { "worldId": "…", "actorId": "…" }
    }
  }
  ```

- 事件策略库是 `adventure-plugin/data/event-policy.json` 的 version 2，键为 `worldId/actorId`。其它版本按无效文件处理。
- 绑定的 watcher 只观察绑定的 `worldId` 和 `actorId`。不同世界出现时，清掉旧基线和排队通知；同一世界重启时保留绑定。
- 同一世界内，一个智能体复用自己原来的 AI 角色；另一个智能体调用 `adventure_join` 会创建另一个 AI 角色，不会接管前一个。

## 系统提示词

每个绑定的智能体会通过 `ctx.systemPrompt.section()` 收到独立的提示词段，包含：

- 当前 `worldId` 和 `actorId`；
- 可用工具、坐标约定、完整地图 legend（含树/树莓丛/兔/鸟/狐、未知 kind 的 `E`/`?` 降级）和格内优先级；
- 当前角色的事件规则；
- 多角色语义：其他人类和 AI 都是独立 controller，不是自己角色的延伸；
- “事件是游戏生成，不是用户消息”“事件自包含”“只在需要时调用 `adventure_get_state`”“`adventure_say` 在游戏窗口中对所有其他角色可见”等规则。

提示词不会清空会话历史；如果要让角色控制与开发对话完全分开，可以在新的 DSH 智能体会话里加入。

## 附近变化事件

### 类型与默认等级

以绑定 AI 角色为中心的切比雪夫距离 ≤ 2（5×5 格）：

| 事件类型 | 触发条件 | 默认等级 |
|---|---|---:|
| `actor_entered` | 任意其他角色从 5×5 外进入 | 2（normal） |
| `actor_left` | 任意其他角色从 5×5 内离开 | 3（high） |
| `actor_moved` | 任意其他角色在 5×5 内移动 | 1（low） |
| `terrain_changed` | 5×5 内任意格子的地形/可走性变化 | 2（normal） |

事件会带上其他角色的名称、`kind`（human/ai）和 `actorId`。AI 自己的移动、AI 自己的说话不会成为自己的事件；其他 AI 的移动会。

### 规则语义

- `level`：事件等级；`wakeAt` 决定没有固定动作的规则何时唤醒。
- `action`：`default`、`notify`、`ignore`、`say`（固定文本）或 `follow`。
- `follow` 追赶事件涉及的角色；`terrain_changed` 的 follow 追赶最近的其他角色。
- `say` 和 `follow` 在插件内执行，**不唤醒模型**；冷却按 `worldId + actorId + 事件类型` 隔离。
- 当前每条规则只能有一个固定动作；`adventure_event_policy` 的 `rules` 是部分更新。

## 连接方式

独立服务端启动后把端口、host token、`worldId`、`worldName`、`generator` 写入 `saves/session.json`。插件在每次工具调用和事件轮询时读取会话文件，只连接本机 `127.0.0.1`。关闭游戏后会话文件被移除，工具和 watcher 会进入等待或报错。

打包/冻结版本默认把数据放在 `Documents\YamAdventure\saves\`。插件在源码会话不存在时会回退该目录（以及 OneDrive 下的 Documents 候选）；可用 `YAM_ADVENTURE_DATA_DIR` 或 `YAM_ADVENTURE_SESSION_FILE` 指定自定义位置。

### API v3

游戏服务端提供：

- `GET /api/world`：世界元数据和全部角色。
- `GET /api/world/view?center=<actorId>&width=&height=`：完整视野，需对应 controller token 或 host token。
- `GET /api/world/observe?center=<actorId>&radius=<n>&since=<revision>&waitMs=<ms>`：紧凑观察与长轮询；watcher 用 host token，故意不发送世界头以发现切换。
- `POST /api/controllers`：host token 创建 controller；`adventure_join` 用它显式恢复或创建自己的 AI 角色。
- `POST /api/actors/<actorId>/commands`：controller token 执行 `move` / `say` / `interact` / `inventory` / `inventory_move`。
- `POST /api/controllers/release`、`POST /api/shutdown`。

`X-Adventure-World` 不匹配时，工具调用在读写前返回 `409 WORLD_MISMATCH`。插件只对当前 world 的绑定产生自动事件；切换世界后不会自动接管新世界。

## 行为与限制

- 一个智能体在一个世界只有一个 AI 角色；同一 DSH 会话再次 `adventure_join` 会复用/改名自己的角色。
- 多个 AI 可以同时存在于一个世界，但每个 AI 的事件策略、watcher 和 controller 是独立的。
- 角色没有“删除”工具；AI 角色会跟随世界存档保留。客户端退出后人类角色仍在，controller 释放，其他窗口可以领取。
- 没有自动巡逻、通用寻路或独立事件循环中的任意脚本动作。
- 没有游戏内呼叫按钮；只有 `adventure_*` 工具可以读取和操作 AI 角色。
- 插件不启动或关闭游戏，也不启动世界管理界面。
