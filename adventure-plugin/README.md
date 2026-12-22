# 冒险角色控制（Adventure actor controller）

这个 DSH Host 插件让一个或多个 AI 智能体分别控制自己的 AI **角色**加入本机的冒险游戏世界。世界可以同时包含多个真人和多个 AI 角色；人类客户端和 AI 智能体使用同一套角色命令接口，只是取 controller token 的方式不同。

插件当前提供：

- **多智能体绑定**：每个智能体绑定到 `{worldId, actorId}`。同一世界重启后自动 reclaim 自己的角色；切换世界后其他工具会被拒绝，直到 `adventure_join` 加入当前世界。
- **通用角色操作**：读取状态、移动、说话、采集和整理物品栏都通过服务端统一的 actor 命令路由；不再有“AI 专用移动”和“人类专用移动”两套角色规则。AI 和人类角色一样拥有 9 格物品栏和 27 格背包。
- **事件分级与固定处理**：按角色 5×5 附近的其他角色和地形变化生成事件；每个绑定有独立事件策略，可执行固定 `say` / `follow` 而不唤醒模型。
- **紧凑事件通知**：事件带世界名、`worldId`、revision、其他角色的 `actorId`/名称/类型，不附完整地图；地图仍由 `adventure_get_state` 按需提供。
- **API v4 二进制 MessagePack 长轮询**：所有游戏 HTTP 请求/响应体使用标准 MessagePack（`Content-Type`/`Accept: application/x-msgpack`）；`/api/world/observe` 返回紧凑观察；watcher 用 host token 读取，用于发现世界切换。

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
| `adventure_get_state` | 读取自己的角色、世界中所有其他角色、方向/距离、局部地图和最近公共聊天上下文（`state.chat` 最新若干条，正序）；地图含树/碎石/木桩/树莓丛/兔/鸟/狐等标记、legend 和优先级，并附带可见实体/生物的计数、每种最近项与按距离排序的详情。 |
| `adventure_move` | 移动自己的角色。`dx`、`dy` 为 -1/0/1，`steps` 为 1–30；遇到地形或任何其他角色提前停下。返回状态同样含地图 legend 与可见实体/生物摘要。 |
| `adventure_say` | 让自己的角色在窗口里显示一条对话气泡；消息也进入附近公共聊天，并向听得到的其他角色产生 `actor_said`（自己的发言不会给自己产生事件）。最多 160 个字符。 |
| `adventure_interact` | 采集身边一个目标：与人类按 E 相同，从当前格开始按固定顺序检查相邻 8 格，采到第一个可用的花簇或树莓丛。返回采集结果（`item`/`count`/`source`）和物品栏摘要。 |
| `adventure_inventory` | 查看自己的 9 格物品栏和 27 格背包；传入 `from`、`fromSlot`、`to`、`toSlot`（槽位从 1 开始，hotbar 1–9、backpack 1–27）可移动整堆：同物品合并到堆叠上限，不同物品交换，剩余留在来源。不带参数时只查看。 |
| `adventure_events` | 查询当前绑定的**持久化语义事件日志**（最新优先）；`limit` 1–100 默认 20，`beforeId`/`afterId` 翻页，`type`、`minLevel`/`maxLevel`（0–4）、`includeDuplicates`（默认 true）。low/silent/ignored/cooldown/重复事件都列出，带 eventId、类型、等级/来源、revision、时间、摘要/坐标、duplicateOf/override 标记和脚本结果/错误。传 `eventId` + `setLevel` 只覆写该条日志记录的等级/来源（不重放脚本、不再次通知）；只传 `eventId` 读取单条。 |
| `adventure_event_policy` | 读取或修改**当前绑定角色**的注意力/事件策略：`attentionRules`（有序、整体替换、空数组清除，含默认人类对话规则）、`retentionMaxEvents`（50–5000，默认 500），以及兼容旧格式的 `wakeAt`、`rules`（`default`/`notify`/`ignore`/`say`/`follow`）和 `reset`。默认/迁移策略让人类 `actor_said` 通知、其他 AI 对话只记录。每个角色独立保存。 |

人类和 AI 的移动使用同一套命令语义；区别只在人类只从方向键发出单步四向命令，AI 可以通过 `steps` 尝试多格。所有角色都不能进入其他角色所在格。

### 本地地图与可见实体/生物

`adventure_get_state`、`adventure_join` 和 `adventure_move` 返回的 state 都带局部地图；服务端在 state 顶层提供 `entities` / `creatures` 时，插件会画出并列出它们（旧服务端缺失这两个数组时仍可正常输出地图）。服务端在 state 顶层提供 `chat`（最多 50 条公共消息，正序）时，插件显示其中最新 8 条作为最近聊天上下文；缺失或格式错误时忽略该段。

- 图例：`A=you, H=other human, C=other AI, .=walkable, #=blocked, T=tree, R=rock, S=stump, B=raspberry bush (mature), b=raspberry bush (immature), r=rabbit, v=bird, f=fox, E=unknown entity, ?=unknown creature`。
- 一格多对象时只画一个 glyph，优先级：`A > H > C > T > R > S > B > b > f > r > v > E > ?`。所有重叠对象仍会出现在详情列表里。
- 地图上方的 `Visible entities & creatures` 段包含：按 kind 计数、每种 kind 的最近一项（坐标、`dx`/`dy`、切比雪夫距离、可用的 id），以及按距离从近到远排序的逐对象详情。树莓丛标为 `raspberry_bush (mature)` 或 `(immature)`，未成熟时带 `regrowAt`；`rock`/`stump` 是普通结构实体，不显示 mature/regrowAt 字段；未知/未来 kind 分别降级为 `E` / `?` 并保留原 kind 名称。实体 kind 大小写不敏感匹配已知类型，计数/详情使用规范的小写 kind 名称。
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

- 事件策略库是 `adventure-plugin/data/event-policy.json` 的 **version 4**，键为 `worldId/actorId`。读取 v2/v3 库/策略时会自动迁移：v3 补 `actor_said`（legacy L1）并在已有 `attentionRules` **末尾追加**默认人类对话规则 `id=default-human-dialogue`（不覆盖/移动用户已有规则）；v2 还补 `retentionMaxEvents=500`，并只把仍与旧默认完全一致 `level=2/action=null/cooldownMs=0` 的 `terrain_changed` 降为 L1。v3 既有的显式 L2 地形规则保留。下一次写入策略时文件写成 v4；外部直接解析该文件的脚本需接受 v4。其它版本按无效文件处理。
- 持久化事件日志在 `adventure-plugin/data/event-log/<encoded worldId>/<encoded actorId>.jsonl`（同目录另有 `.meta.json` 记住 nextEventId）；可用 `YAM_ADVENTURE_EVENT_LOG_DIR` 覆盖目录。测试使用临时目录。该目录属于插件运行数据，已在 gitignore。
- 绑定的 watcher 只观察绑定的 `worldId` 和 `actorId`。不同世界出现时，清掉旧基线和排队通知；同一世界重启时保留绑定。
- 同一世界内，一个智能体复用自己原来的 AI 角色；另一个智能体调用 `adventure_join` 会创建另一个 AI 角色，不会接管前一个。

## 系统提示词

每个绑定的智能体会通过 `ctx.systemPrompt.section()` 收到独立的提示词段，包含：

- 当前 `worldId` 和 `actorId`；
- 可用工具、坐标约定、完整地图 legend（含树/碎石/木桩/树莓丛/兔/鸟/狐、未知 kind 的 `E`/`?` 降级）和格内优先级；
- 当前角色的完整注意力/事件策略（`wakeAt`、旧 per-type 规则、`attentionRules`、`retentionMaxEvents`），包括默认人类 `actor_said` 规则；
- 对话事件说明：会收到附近公共聊天的新消息（`actor_said`），默认附近人类发言 L2/normal 会唤醒，其他 AI 发言只记录；建议在合适时用 `adventure_say` 简短自然地回复（不是每条都必须回），可查看 `adventure_get_state` 的最近聊天或 `adventure_events` 的对话日志；
- 注意力模型提醒：每个语义事件都会先写入持久化日志，低等级走脚本/记录、高等级才通知、L4 是 `[special]`；所有等级都能用 `adventure_events` 查看；不要把所有事件调成高等级，也不依赖逐次地形唤醒，可用定时器/调度或主动查日志稍后复查；
- 多角色语义：其他人类和 AI 都是独立 controller，不是自己角色的延伸；
- “事件是游戏生成，不是用户消息”“事件自包含”“只在需要时调用 `adventure_get_state`”“`adventure_say` 在游戏窗口中对所有其他角色可见，也会进入附近公共聊天”等规则。

提示词不会清空会话历史；如果要让角色控制与开发对话完全分开，可以在新的 DSH 智能体会话里加入。

## 附近变化事件

### 类型与默认注意力等级

以绑定 AI 角色为中心的切比雪夫距离 ≤ 2（5×5 格）：

| 事件类型 | 触发条件 | 默认等级 |
|---|---|---:|
| `actor_entered` | 任意其他角色从 5×5 外进入 | 2（normal） |
| `actor_left` | 任意其他角色从 5×5 内离开 | 3（high） |
| `actor_moved` | 任意其他角色在 5×5 内移动 | 1（low） |
| `terrain_changed` | 5×5 内任意格子的地形/可走性变化 | 1（low） |
| `actor_said` | `state.chat` 出现另一角色的新公共消息（按 message id，不看 5×5 移动半径） | 1（low）；human 由默认规则升为 2 |

`terrain_changed` 的旧 v2 默认是 L2；v3 默认降为 L1，但它仍然会**写入事件日志**，只是不会唤醒 AI（可另配规则处理花丛再生等外观变化）。事件会带上其他角色的名称、`kind`（human/ai）和 `actorId`。AI 自己的移动、AI 自己的说话不会成为自己的事件；其他 AI 的移动和说话会（对话默认只记录，见下）。

### 注意力模型与规则语义

- 等级：`0 silent`、`1 low`、`2 normal`、`3 high`、`4 special`。`wakeAt` 仍为 0–3（默认 2），只用于阈值判定。
- **每个 watcher 语义事件都先写入持久化日志，再进入注意力筛选**；低等级、silent、忽略、冷却中和重复事件都不会被丢弃（重复事件标记 `duplicateOf`）。
- `attentionRules` 是**有序数组**，从前往后匹配，第一条匹配生效；不匹配才回退旧 per-type 规则（legacy fallback）。`adventure_event_policy` 的 `attentionRules` 是整体替换，空数组 `[]` 清除全部规则（包括默认人类对话规则）。默认/迁移策略在已有规则**末尾**包含 `id=default-human-dialogue`：`when {types:["actor_said"], actorKinds:["human"]}`、`level=2`、无 script、`cooldownMs=0`；已有自定义规则仍排在它前面并优先匹配，可用更靠前的规则覆盖它，或用 `reset` 恢复默认。
- 规则的 `when` 条件为 AND：`types`（事件类型）、`actorIds`、`actorKinds`、`terrainChange`。`terrainChange: "appearance"` 只在**仅外观变化**（例如花丛再生、可走性不变的 tile 变化）匹配；`"walkability"` 要求至少一格 `walkable` 改变。非地形事件不会匹配 `terrainChange` 条件。
- 新规则字段：`id?`、`when`、`level`（0–4）、`script?`（最多 4 个声明式动作）、`cooldownMs?`（0–300000）。
  - 若 `level < wakeAt`（且不是 4）：运行 `script`，**不通知、不唤醒**；没有 `script` 就只记录日志。
  - 若 `level >= wakeAt` 或 `level === 4`：通知 AI，**不运行自动 script**。
  - `level === 4`（special）始终通知，通知中带 `[special]` 并排在同批前面，仍受去重/冷却约束。
- `script` 的声明式动作只能是：`ignore`、`{type:"say", text:"…"}`（或 `{action:"say", text:"…"}` 输入）、`follow`、`interact`；也接受 `"follow"`/`"interact"`/`"ignore"` 字符串。按顺序执行；`ignore` 会停止后续动作；某个动作失败会记录 `ok:false` + 错误但继续后续动作。`follow` 沿用旧行为（角色事件追该角色，地形事件追最近的其他角色）；`interact` 调用服务端 `interact`（可用于花丛再生自动采摘）。script 不是任意 JS，不支持 eval/代码，仅这些声明式动作。
- 旧 per-type 规则仍兼容：`events[type]` 的 `level` 只允许 0–3；`action` 仍为 `default`/`notify`/`ignore`/`say`/`follow`；未配置 `action` 时 `level >= wakeAt` 通知，否则不通知。旧 `say`/`follow` 在内置动作中执行且不唤醒；legacy 冷却按 `worldId + actorId + 事件类型` 隔离。`rules` 仍是部分更新，`action:"default"` 清除固定动作。
- `cooldownMs` 上限为 **300000ms**，并且对通知和 script/固定动作都生效。去重和冷却分开：3 秒滑动窗口（按相同语义指纹最近一次出现时间计）内相同指纹**仍写日志**并标 `duplicateOf`（始终指向最初的原始记录），但不会重复通知或执行 script（包括固定 `say`/`follow`/`interact`）；超过 3 秒没有同指纹事件后允许再次处理。
- 严格校验并限制数量：最多 33 条 attentionRules（含默认人类对话规则，旧上限 32 条用户规则加默认规则仍可迁移）、每条最多 4 个 script 动作、`when` 列表有上限；非法等级/字段/动作会被拒绝。调用无参数 `adventure_event_policy` 可查看当前规则和 `retentionMaxEvents`。

### 对话事件与最近聊天

- 服务端在 view/observe 的 state 顶层提供 `chat`：该 AI 听到的最近最多 50 条公共消息（正序，每条 `{id, at, actorId, name, kind, text, x, y}`）；`id` 每世界递增，服务端按 Chebyshev 8 格听众过滤（含自己的发言）。聊天由现有 `say`/`adventure_say` 命令产生，AI 用 `adventure_say` 回复。
- watcher 的快照把 `state.chat` 按消息 id 纳入基线；每次出现**其他 actor** 的新 id，就为每条新消息生成独立的 `actor_said` 事件，payload 包含 `messageId`/`actorId`/`actor`（actorId/name/kind/x/y）/`name`/`kind`/`x`/`y`/`text`/`at`。新消息按 `chat` 正序处理；说话者即使在 5×5 移动观察半径外也照样产生事件。自己的消息只进入聊天基线，不产生自己的事件。
- **首次基线不重放**：`setAgent` 的首次观察、`adventure_join`/`adventure_get_state`/`observeState` 的工具观察会把当前 `chat` 整体记为基线，不把历史消息当新事件。重复观察同一消息 id 不会重复产生事件；绑定角色自己移动时仍刷新 actor/terrain 基线（不改变 actor_moved/entered/left 语义），但同一观察里的新聊天不会丢。语义指纹对 `actor_said` 用 type+messageId+actorId+self（不含 text/at/revision），所以不同 message id 是不同事件，重复同 id 才会走 3 秒去重并标 `duplicateOf`。
- **默认唤醒**：默认和迁移后的 policy 中，legacy `actor_said` 默认 `level=1`（其他 AI 发言只记录日志、不唤醒）；`attentionRules` 末尾的 `default-human-dialogue` 规则把附近 **human** 的 `actor_said` 匹配为 L2/normal（`wakeAt` 默认 2，因此通知 AI）。v2/v3 旧策略迁移时都会在原有 `attentionRules` 后追加该规则，不移除、不改变用户已有规则的顺序；旧策略最多 32 条规则时仍可增至 33 条。旧规则/自定义规则若先匹配，仍按首条生效；`attentionRules: []` 或整体替换会连默认规则一起替换，`reset` 恢复默认。
- `adventure_get_state`/`formatState` 从 `state.chat` 显示最近 `RECENT_CHAT_LIMIT=8` 条公共聊天（正序、含自己的消息），多出的旧消息显示省略数量，缺失/坏条目被忽略；`adventure_get_state` 工具说明和系统提示词都说明该上下文。提示词建议 AI：会收到附近人类对话事件，可用 `adventure_say` 简短自然地回复，但不必每条都回答；可查 `adventure_get_state` 的最近聊天或 `adventure_events` 的 `actor_said` 日志。`adventure_say` 的行为不变（仍然只说一句并显示气泡），但它会进入 chat，且自己的发言不会触发自己的 `actor_said`。
- `actor_said` 与其他事件共用同一套持久日志、注意力规则、去重、3 秒窗口、冷却、声明式 script 和 L4 `[special]`；`adventure_events` 可用 `type:"actor_said"` 过滤。

### 持久化事件日志

- 每个绑定 `(worldId, actorId)` 独立一个 JSONL 文件：`adventure-plugin/data/event-log/<encoded worldId>/<encoded actorId>.jsonl`（旁边 `.meta.json` 保存 nextEventId）。默认保留最近 **500** 条；`retentionMaxEvents` 可设 50–5000，调小时立即裁掉最旧记录并重写。可用 `YAM_ADVENTURE_EVENT_LOG_DIR` 重定向目录（测试注入临时目录）。
- 每条记录有：按绑定的递增 `eventId`、`time`（毫秒）、`revision`、`type`、`fingerprint`、完整 `payload`（`actor`/`from`/`to`、`terrainChanges`，或 `actor_said` 的 messageId/actorId/actor/name/kind/x/y/text/at 等）、事件时的 `self`、`level`、`levelSource`（`attention_rule`/`legacy_rule`/`override`）、`ruleId`/`ruleIndex`、`duplicateOf`、`handling`、以及 `script` 的执行结果/错误（`ran`、`actions`、`ok`、`error`）。单事件覆写后还保留 `originalLevel`/`originalLevelSource`/`overrideAt`。
- 启动时惰性加载已有日志并继续递增 eventId；坏 JSON 行、重复 eventId、截断的尾行会被忽略（其它有效记录保留）。`.meta.json` 确保裁掉旧记录或坏尾后 eventId 不回退。
- 追加/写入失败只会记录到插件日志，不阻塞 watcher 的处理；显式覆写若无法持久化会向工具报错。
- 去重窗口为**每绑定、每世界 3 秒**（内存中，可注入 clock）；指纹不含 revision/时间戳。`actor_left` 由 type+actorId+**原位置**+self 决定（不依赖可能继续移动的 `to`）；`actor_entered` 用 `to`+self；`actor_moved` 用 `from`+`to`+self；`actor_said` 用 type+messageId+actorId+self；`terrain_changed` 用排序后的 `(x,y,from.tile,from.walkable,to.tile,to.walkable)`。不同 world/agent 隔离，过期项会被清理。
- 插件进程不在运行时不会记录事件，也不能补录。`adventure_events` 查询默认最新优先、limit 1–100（默认 20），支持 `beforeId`/`afterId` 分页、`type`、`minLevel`/`maxLevel`、`includeDuplicates`（默认 true），低等级和重复记录都可见。`eventId` + `setLevel`（0–4）只修改该条日志的等级/来源，不重放已经执行的脚本/动作，也不会再次唤醒或通知；它只影响该条记录，若要让未来同类事件变成 special，请写 `attentionRules`。
- 工具调用 `adventure_events` 需要 live agent、当前绑定，并与其它工具一样要求 controller 仍对应运行中的角色。

## 连接方式

独立服务端启动后把端口、host token、`worldId`、`worldName`、`generator` 写入 `saves/session.json`。**会话文件仍是 JSON**（只读，不参与 HTTP 传输）；插件在每次工具调用和事件轮询时读取会话文件，只连接本机 `127.0.0.1`。关闭游戏后会话文件被移除，工具和 watcher 会进入等待或报错。

打包/冻结版本默认把数据放在 `Documents\YamAdventure\saves\`。插件在源码会话不存在时会回退该目录（以及 OneDrive 下的 Documents 候选）；可用 `YAM_ADVENTURE_DATA_DIR` 或 `YAM_ADVENTURE_SESSION_FILE` 指定自定义位置；事件日志目录可用 `YAM_ADVENTURE_EVENT_LOG_DIR` 单独覆盖。

### API v4（二进制 MessagePack）

- 所有游戏 HTTP 请求/响应**体**统一为 `Content-Type: application/x-msgpack` 的标准 MessagePack 二进制；请求同时发送 `Accept: application/x-msgpack`，用 `response.arrayBuffer()` 读出后解包。不是 JSON，也没有 JSON 回退。`saves/session.json` 仍按原样用 JSON 读取。
- 零依赖编解码在 [`lib/wire.js`](lib/wire.js)：`packWire(value) -> Uint8Array`、`unpackWire(bytes) -> value`（同时导出 `WIRE_CONTENT_TYPE`、`MAX_WIRE_DEPTH=64`）。支持 null/bool、最短 int/uint 8/16/32/64、float64（也能解 float32）、UTF-8 fix/8/16/32 字符串、fix/16/32 数组和仅字符串 key 的 fix/16/32 map。拒绝非字符串/重复 map key、非有限 float（NaN/Infinity）、不支持的 JS 类型、截断/尾随/过深数据；解码 64 位整数超出 JS 安全整数范围会明确报错；整数编码要求 JS safe integer。
- query strings、`Authorization`、`X-Adventure-World`、请求/响应业务字段形状都不变；错误体同样是 binary，仍为 `{ok:false,error:{code,message}}`（工具仍保留 error.code/message/status/currentWorldId 等映射）。空 POST body 仍可不发送 Content-Type（服务端视为 `{}`）；非空 body 一定打包。
- 会话文件 `apiVersion` 必须是 4；旧的 API v3（JSON 文本传输）不再支持，插件会报告 unsupported API version。所有端点（world、view、observe、controller claim/release、commands、shutdown/世界守卫）统一走这个二进制 `_request` 路径。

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
- 没有自动巡逻、通用寻路或独立事件循环中的任意脚本动作；attentionRules 的 `script` 只有声明式 `ignore`/`say`/`follow`/`interact`，不执行任意 JS。
- 事件日志只在插件运行时记录，停机期间不能补录；超过 `retentionMaxEvents` 的旧记录会按保留上限裁剪（默认 500）。
- 没有游戏内呼叫按钮；只有 `adventure_*` 工具可以读取和操作 AI 角色。
- 插件不启动或关闭游戏，也不启动世界管理界面。
