# 冒险角色控制（Adventure actor controller）

这个 DSH Host 插件让一个或多个 AI 智能体使用各自的 **Adventure 账号**登录并控制自己的 AI **角色**加入本机的冒险游戏世界。每个账号在每个世界恰好拥有一个 AI 角色；登录后插件在 `adventure-plugin/data/account.json` 只保存服务器返回的 `resumeToken`（**绝不保存密码**）及必要的 world/actor 元数据。人类客户端和 AI 智能体仍使用同一套角色命令接口。

插件当前提供：

- **账号登录与自动续接**：`adventure_login` 用昵称 + 密码登录；只有首次注册新账号才额外提供当前世界的 `joinCode`。服务器在 register/密码 login 时轮换 `resumeToken`（插件立即保存新值），resume 保留 token 但接管 controller。新 DSH 对话自动用保存的 token 恢复**同一账号的同一角色**并接管 controller。`adventure_logout` 立即隐藏角色、撤销 controller/resume token 并删除本地凭据。
- **多对话/多账号**：每个 DSH 对话有独立的 controller 授权；同账号的多个对话只有一个持 controller，旧对话不会在失败后自动反抢。不同账号（同一世界）各有自己的角色。没有账号凭据的对话只会要求 `adventure_login`，**不会**创建角色；旧的 host-token 创建/认领入口已删除。
- **在线心跳**：watcher 存活期间插件按不超过 10 秒的间隔发送 `POST /api/accounts/heartbeat`（若会话文件报告更短的 presence grace，则进一步缩短）。agent dispose / watcher 停止后心跳停止，服务器在 grace（默认 30 秒）后隐藏角色，但角色状态和存档保留。
- **通用角色操作**：读取状态、移动、说话、采集、使用物品、休息、睡眠和整理物品栏都通过服务端统一的 actor 命令路由；不再有“AI 专用移动”和“人类专用移动”两套角色规则。AI 和人类角色一样拥有左右手各 3 格（`right_hand` / `left_hand`）加 27 格背包，没有 9 格 hotbar。
- **事件分级与固定处理**：按角色 5×5 附近的其他角色和地形变化生成事件；每个绑定有独立事件策略，可执行固定 `say` / `follow` 而不唤醒模型。
- **紧凑事件通知**：事件带世界名、`worldId`、revision、其他角色的 `actorId`/名称/类型，不附完整地图；地图仍由 `adventure_get_state` 按需提供。
- **API v6 二进制 MessagePack 长轮询**：所有游戏 HTTP 请求/响应体使用标准 MessagePack（`Content-Type`/`Accept: application/x-msgpack`）；`/api/world/observe` 返回紧凑观察；watcher 用 host token 只做世界读取/观察，controller 操作全部使用账号登录换取的 controller token。

## 使用

1. 在仓库根目录打开管理界面：

   ```powershell
   python -m adventure
   ```

   选择一个世界并点击“启动世界”。服务端会先生成 `saves/session.json`，再打开第一个客户端；客户端领取世界中第一个空闲的人类角色。

2. 在这个 DSH 会话里让 AI 登录，例如说“用昵称 Alice、密码 … 登录；这是第一次注册，join code 是 …”。AI 调用 `adventure_login`；首次注册（带 `joinCode`）会创建该账号在本世界唯一的 AI 角色，已有账号直接省略 `joinCode` 用密码登录。没有 `adventure_join`，也不再有“让 AI 直接加入并创建角色”的入口。
3. 如果希望多个 AI 同时在场，请为另一个 DSH 智能体注册/登录**另一个账号**（每个账号每世界只有一个角色）。同一账号在新对话中会自动恢复并接管同一角色，而不是创建第二个角色。
4. 人类玩家可以在管理界面点击“添加玩家”打开更多本机客户端窗口。每个窗口会领取一个人类角色。
5. 关闭并重新启动同一个世界时，账号角色 ID 和保存的 `resumeToken` 不变，插件会在新对话或合理的一次性恢复时自动 resume 并恢复可见。如果管理界面启动的是另一个世界，旧世界的凭据会被明确拒绝，**不会自动创建新角色**；需要在新世界用 `adventure_login`（必要时带当前 join code 注册）登录。
6. 想离开游戏或停止自动续接时调用 `adventure_logout`：角色立即隐藏、controller 和 resume token 被撤销、本地凭据被删除；角色存档仍保留，下一次 `adventure_login` 可重新进入同一角色。

绑定文件（`adventure-plugin/data/binding.json`，version 3）只记录 `{worldId, actorId}` 供提示词/状态显示；它不是登录凭据，也不能再用来领取角色。账号凭据文件（`adventure-plugin/data/account.json`，version 1）只接受当前结构，损坏或旧版本会被报告并需要重新 `adventure_login`。

## 工具

| 工具 | 作用 |
|---|---|
| `adventure_login` | 用 `name`（账号昵称）和 `password` 登录。仅首次注册新账号时再传 `joinCode`（当前世界的 join code，由世界管理器显示）；已有账号省略 `joinCode`。成功后插件保存返回的 resume token（不保存密码）、绑定本对话并启动心跳。返回角色状态（含局部地图、图例、可见实体/生物摘要）。**没有 `adventure_join`，注册是唯一创建角色的方式。** |
| `adventure_logout` | 立即隐藏当前账号角色、释放 controller、撤销 resume token，并删除本地凭据。角色状态保留在存档中；再次 `adventure_login` 可回来。 |
| `adventure_get_state` | 读取自己的角色、世界中所有其他角色、方向/距离、局部地图和最近公共聊天上下文（`state.chat` 最新若干条，正序）；地图含树/碎石/木桩/树莓丛/兔/鸟/狐等标记、legend 和优先级，并附带可见实体/生物的计数、每种最近项与按距离排序的详情。若服务端提供 `solar`，还显示角色经度对应的本地太阳时、昼夜阶段和日照百分比。若提供 `body`，附一行 `Body:`：公开需求（hydration、nutrition、temperature、energy（精力/疲劳）、morale）、病症名与阶段（例如 `流感 (flu, symptomatic)`）、症状、`resting` 以及睡眠状态（`awake`，或 `sleeping (sleep quality 0.73; elapsed 1.5/4.0 game hours; remaining 2.5 game hours; cannot wake yet)` 这类包含质量、已睡/剩余游戏小时和能否醒来的状态）。隐藏的 health、sleepDebt、reserve 不显示。 |
| `adventure_move` | 移动自己的角色。`dx`、`dy` 为 -1/0/1，`steps` 为 1–30；遇到地形或任何其他角色提前停下。返回状态同样含地图 legend 与可见实体/生物摘要。 |
| `adventure_say` | 让自己的角色在窗口里显示一条对话气泡；消息也进入附近公共聊天，并向听得到的其他角色产生 `actor_said`（自己的发言不会给自己产生事件）。最多 160 个字符。 |
| `adventure_interact` | 采集身边一个目标或喝水：与人类按 E 相同，从当前格开始按固定顺序检查当前格和相邻 8 格：优先花簇/树莓丛，再是树上枯枝，最后在河/溪/大河旁喝淡水。返回采集/饮水结果和物品栏摘要。 |
| `adventure_use_item` | 使用一只手里的物品：`hand` 为 `left`/`right`，`slot` 为 1–3（该手内从 1 开始）。3 个枯枝（twig）在相邻空格生成点燃的营火并消耗 3 个枯枝；树莓（raspberry）恢复营养和水分；花簇（flower_cluster）恢复士气。使用物品会结束 `resting`。若角色正在睡眠：不足 4.0 游戏小时时服务器会拒绝该物理动作（返回最低睡眠时长的错误）并保持睡眠；睡满后先唤醒再执行。返回结果、刷新后的物品栏和 `Body:` 行。 |
| `adventure_rest` | 在点燃的营火旁开始、停止或切换**火边短休**（人类客户端 R 键）：`resting=true` 需要 2 格内有营火，否则服务器返回 `campfire_required`；`resting=false` 停止；省略 `resting` 则读取当前状态后切换。rest 提升精力和士气恢复，**不是睡眠**；若角色正在睡眠，不足 4.0 游戏小时时 rest 也会被拒绝并保持睡眠，睡满后才唤醒并执行。 |
| `adventure_sleep` | 开始、停止或切换**睡眠**（人类客户端 Ctrl+R）：`sleeping=true` 入睡，`sleeping=false` 醒来，省略则读取当前状态后切换。睡眠是至少 **4.0 游戏小时（4 现实分钟）**的承诺期：在睡满前，提前 `sleeping=false` 以及移动、采集、使用物品、rest 等物理动作都会被服务器拒绝并返回最低睡眠时长提示，角色保持睡眠；**没有自动唤醒**。睡满后 `sleepCanWake` 为 true，需要显式调用 `adventure_sleep {sleeping:false}` 才醒来。任何角色都能在任何地点睡觉，**不需要营火**，与 `adventure_rest` 的火边短休不同。睡眠恢复精力很强：质量 1.0 时每游戏小时恢复 30 点能量，且不依赖隐藏的 health。睡眠质量取决于环境，并在睡眠时显示在 `Body:` 行；返回结果也带 `sleepElapsed`/`sleepCanWake`（服务端提供时）与更新后的 `Body:` 行。 |
| `adventure_inventory` | 查看自己左右手各 3 格（`right_hand`、`left_hand`）与 27 格背包（`backpack`）；槽位从 1 开始（手 1–3、backpack 1–27）。传入 `from`、`fromSlot`、`to`、`toSlot` 可移动整堆：同物品合并到堆叠上限，不同物品交换，剩余留在来源。没有 9 格 hotbar。不带参数时只查看。 |
| `adventure_events` | 查询当前绑定的**持久化语义事件日志**（最新优先）；`limit` 1–100 默认 20，`beforeId`/`afterId` 翻页，`type`、`minLevel`/`maxLevel`（0–4）、`includeDuplicates`（默认 true）。low/silent/ignored/cooldown/重复事件都列出，带 eventId、类型、等级/来源、revision、时间、摘要/坐标、duplicateOf/override 标记和脚本结果/错误。传 `eventId` + `setLevel` 只覆写该条日志记录的等级/来源（不重放脚本、不再次通知）；只传 `eventId` 读取单条。 |
| `adventure_event_policy` | 读取或修改**当前绑定角色**的注意力/事件策略：`attentionRules`（有序、整体替换、空数组清除，含默认人类对话规则）、`retentionMaxEvents`（50–5000，默认 500），以及当前 per-type `wakeAt`、`rules`（`default`/`notify`/`ignore`/`say`/`follow`）和 `reset`。默认策略让人类 `actor_said` 通知、其他 AI 对话只记录。每个角色独立保存。 |

人类和 AI 的移动使用同一套命令语义；区别只在人类只从方向键发出单步四向命令，AI 可以通过 `steps` 尝试多格。所有角色都不能进入其他角色所在格。

### 本地地图与可见实体/生物

`adventure_get_state`、`adventure_login` 和 `adventure_move` 返回的 state 都带局部地图；当前 API v6 服务端的 state 顶层 `entities` / `creatures` 数组会画在地图上并在可见对象区列出（没有对象时显示 `none visible`）。state 顶层 `chat`（最多 50 条公共消息，正序）显示其中最新 8 条作为最近聊天上下文。

- 当服务端的 state 顶层有有效的 `solar` 对象时，`formatState`（`adventure_get_state`、`adventure_login`、`adventure_move` 的文本）会在角色行后附一行，例如 `Local solar time: 12:34 (day), daylight 93%.`。该行只读显示 `localClock`、`period`（`night` / `twilight` / `day`）和 `daylight`（0–1 显示为百分比）；它表示角色经度（东西位置）对应的本地太阳时和日照，随经度变化，不是全局世界昼夜开关。旧服务端缺少 `solar`，或对象/字段类型、范围无效时，该行直接省略，其余输出不变，也不会抛错。
- 当服务端的 state 顶层有有效的 `structures` 列表时，`formatState` 会在可见实体/生物摘要后附一行，例如 `Structure blocks in view: wall 4, pillar 3, floor 12, rubble 5. Nearest: wall at (3, 2), distance 2.`。它读取 `kind`（`wall` / `pillar` / `floor` / `rubble`）、整数 `x`/`y` 与 `variant`；只统计合法条目，按固定 kind 顺序；`wall` 与 `pillar` 阻挡移动，`floor` 与 `rubble` 可通行；最近项按切比雪夫距离计算（绑定角色在附近时）。`structures` 缺失、不是数组、为空或条目全部无效时省略该行，输出与旧版一致。这些是独立废墟，没有任务/任务点/NPC/物品语义；地图 glyph 不改动。
- 当服务端提供 `state.body` 时，`Body:` 行显示 hydration、nutrition、temperature、energy（精力/疲劳；没有 attention 属性）和 morale 五项公开需求，conditions（名称与阶段，例如 `流感 (flu, symptomatic)`）、symptoms、`resting`（仅 true 时）以及睡眠状态。睡眠时显示 `sleeping (sleep quality 0.73)`（quality 为 0–1）；当顶层 `sleepElapsed`/`sleepCanWake` 可用时，还会显示 `elapsed 1.5/4.0 game hours; remaining 2.5 game hours; cannot wake yet`，睡满后显示 `elapsed 4.5 game hours; can wake now`。`sleepElapsed` 是当前这次睡眠已睡的游戏小时（清醒时为 0），`sleepCanWake` 表示是否已达到至少 4.0 游戏小时、可以醒来；睡满前提前醒来和物理动作会被拒绝，且不会自动醒。清醒时仍只显示 `awake`（忽略残留的 elapsed/quality）。新字段缺失或类型非法时对应的附加信息直接省略：旧服务端仍输出原来的 `sleeping (sleep quality 0.73)`/`sleeping`，旧服务端没有 `sleeping` 字段时该行与原来完全一致。隐藏的 health、sleepDebt、reserve 从不出现在文本中。API v6 state / observation 顶层提供 `sleeping`、`sleepElapsed`、`sleepCanWake`、`sleepQuality`；`sleep` 是至少 4.0 游戏小时（4 现实分钟）的承诺期，没有自动唤醒，睡满后需显式 `sleep` 命令醒来；质量 1.0 时每游戏小时恢复 30 点能量且不依赖隐藏 health。`move`/`interact`/`use_item`/`rest` 在睡满前被拒绝并保持睡眠，睡满后先唤醒再执行。
- 图例：`A=you, H=other human, C=other AI, .=walkable, #=blocked, T=tree, R=rock, S=stump, B=raspberry bush (mature), b=raspberry bush (immature), r=rabbit, v=bird, f=fox, E=unknown entity, ?=unknown creature`。
- 一格多对象时只画一个 glyph，优先级：`A > H > C > T > R > S > B > b > f > r > v > E > ?`。所有重叠对象仍会出现在详情列表里。
- 地图上方的 `Visible entities & creatures` 段包含：按 kind 计数、每种 kind 的最近一项（坐标、`dx`/`dy`、切比雪夫距离、可用的 id），以及按距离从近到远排序的逐对象详情。树莓丛标为 `raspberry_bush (mature)` 或 `(immature)`，未成熟时带 `regrowAt`；`rock`/`stump` 是普通结构实体，不显示 mature/regrowAt 字段；未知/未来 kind 分别降级为 `E` / `?` 并保留原 kind 名称。实体 kind 大小写不敏感匹配已知类型，计数/详情使用规范的小写 kind 名称。
- 为避免 `move` 等结果过长：详情最多 16 条、最近 kind 与计数各最多 8 种；被省略的数量会明确写出（如 `showing 16 of 30, 14 more omitted`）。自动事件不因实体/生物移动而额外唤醒。
- 未知/未来 kind 不会报错：实体画 `E`、生物画 `?`，并在计数、最近项和详情里保留原 kind 名称。

## 账号、绑定与 controller

- host token 来自会话文件，只用于世界读取、watcher 的 `observe` 长轮询等只读操作（以及服务端自己的停服入口）。插件**不再**用 host token 调用 `/api/controllers` 创建或认领角色；账号角色只能通过账号 register/login/resume 进入。
- `adventure_login` 成功（register、password login 或 resume）后，服务器返回新的 controller token。插件按 **DSH agent/conversation id** 在内存中保存该 controller 授权（不落盘），工具、移动和固定动作都只带自己对话的授权。新 login/resume 会让服务器撤销旧 controller；插件同时删除其他对话针对同一角色的本地授权并停止它们的 watcher/心跳，记录接管提示。旧对话此后调用工具会得到明确的“被其他对话接管/请 adventure_login”错误，**不会**自动 resume 把 controller 抢回来。
- 账号凭据文件是 `adventure-plugin/data/account.json`（version 1）：

  ```json
  {
    "version": 1,
    "resumeToken": "…",
    "resumeRevision": 2,
    "worldId": "…",
    "worldName": "…",
    "accountName": "…",
    "actorId": "…",
    "actorName": "…",
    "kind": "ai",
    "savedAt": "…"
  }
  ```

  文件只保存 allowlist 字段；**从不保存 password，也不保存 controller token**。register 和密码 login 返回新 `resumeToken` 时立即替换保存；resume 成功保留同一 token（若服务器返回新值则以返回值为准）；`adventure_logout` 删除该文件。写入是原子的，权限为仅当前用户可访问（POSIX mode 0600）。该文件属于插件运行数据，已在 gitignore。
- 自动 resume 规则（避免多对话互抢）：
  - `agent/created`（新 DSH 对话）发现保存的账号凭据时会后台尝试 resume；新对话没有任何旧绑定，所以可以接管该账号的 controller。第一个工具调用也会等待/触发同一个进行中的恢复。
  - 已有**同一角色绑定**的对话只有在没有其他存活对话持该角色 controller 时才会自动恢复。若另一个存活对话正持 controller，它只记录清晰提示，绝不自动抢回。
  - 服务器重启（session 的 `startedAt`/host token 变化或 controller 失效）后，存活 watcher 的下一次心跳或下一次工具调用会做一次性恢复；恢复成功后不会反复 resume。同一个 agent/凭据/server epoch 的失败会被记住，`INVALID_RESUME_TOKEN` 会清除本地 token 并提示 `adventure_login`。
  - 如果 controller 在同一服务器会话内失效（被其他进程/对话接管、controller TTL 过期或外部撤销）而服务器并没有重启，watcher 的心跳会停止、该对话的自动 resume 会被禁用，并提示 `adventure_login`；不会自动抢回 controller。
  - **只有 subagent tree 的 root（顶层会话）能拥有账号**：`ctx.subagents.rootOf(agent) === agent` 才是 root；`rootOf` 抛出 `UNAUTHORIZED` 的委派子智能体不是 root。`agent/created`、插件启动列表、工具预检（`prepareAgent`）、`adventure_login`/`adventure_logout` 都只接受 root；子智能体不会触发自动 resume、不会创建绑定或接管 controller，调用 Adventure 工具会得到“账号属于主对话”的明确错误。若 profile 没有 subagents 服务（`ctx.get('subagents')` 返回 undefined），则按普通/root 智能体处理；插件没有把 subagents 作为必需 inject。
  - 如果保存的凭据属于另一个 `worldId`，插件直接给出“凭据属于世界 X，但当前是世界 Y”的提示，不发送 resume、不创建角色、不清除原世界凭据。切换世界需要在新世界 `adventure_login`。
- 心跳：每个绑定的存活 watcher 持有一个 `AdventureHeartbeat`，默认 10 秒（`AdventureHeartbeat` 上限 10 秒；若会话 `presenceGraceSeconds` 更短则取 grace/3，最低 25ms 仅用于测试）。它是顺序的：同一时间只有一个 timer/一个在途请求，下一次只在当前请求结束后调度。`agent/disposed`、watcher 停止、插槽卸载都会清除 timer 并 abort 在途请求，因此服务器在 grace 后隐藏角色。`stopRuntime` 统一负责停止 watcher 和心跳，不会留下重复 timer。普通 controller 工具请求也会刷新在线状态；隐藏后普通请求返回 `ACCOUNT_OFFLINE`，服务层会先做一次 heartbeat 恢复再重试。
- 绑定文件是 `adventure-plugin/data/binding.json`：

  ```json
  {
    "version": 3,
    "bindings": {
      "agent-id": { "worldId": "…", "actorId": "…" }
    }
  }
  ```

- 绑定文件不是登录凭据。没有对应账号凭据/controller 的旧绑定（包括旧版 `adventure_join` 时代留下的绑定）不会被用来创建、认领或自动改名任何角色；工具会提示 `adventure_login`，需要时由账号登录覆盖该绑定。
- 事件策略库是 `adventure-plugin/data/event-policy.json` 的 **version 4（仅当前版本）**，键为 `worldId/actorId`，每个策略条目自身也必须是 `version: 4`。**不读取/迁移 v2、v3 等旧策略**：整库版本不符会被视为无效，插件记录日志并对绑定使用默认策略（不迁移）；v4 库中个别版本不符/无效的条目会被忽略，该绑定同样使用默认策略。下一次写入会以 v4 重写整个库（旧条目不会保留）。外部直接解析该文件的脚本需接受 v4。
- 持久化事件日志在 `adventure-plugin/data/event-log/<encoded worldId>/<encoded actorId>.jsonl`（同目录另有 `.meta.json` 记住 nextEventId）；可用 `YAM_ADVENTURE_EVENT_LOG_DIR` 覆盖目录。测试使用临时目录。该目录属于插件运行数据，已在 gitignore。
- 绑定的 watcher 只观察绑定的 `worldId` 和 `actorId`。不同世界出现时，清掉旧基线、排队通知并停止该 watcher/心跳，提示重新登录；同一世界重启时保留绑定并做一次性账号恢复。
- 每个账号在每个世界恰好一个 AI 角色；同一账号的新 DSH 对话复用/接管这个角色，不能创建第二个。不同账号在同一世界各有自己的角色；没有 `adventure_join` 或 `nearActorId` 这类“直接创建角色”的参数了。

## 系统提示词

每个智能体都会通过 `ctx.systemPrompt.section()` 收到提示词。绑定/已登录的 root 智能体收到完整控制提示词，未绑定 root 收到简短的 “Adventure account (not signed in)” 提示（要求 `adventure_login`，禁止创建角色）；委派子智能体只收到 “Adventure account (main conversation only)” 提示，要求它不要使用 Adventure 工具而向主对话报告。完整提示词包含：

- 当前 `worldId` 和 `actorId`；
- 账号/角色状态（账号昵称、角色名、世界名）、resume token 仅本地保存（不保存密码）的说明、自动恢复/接管规则、心跳与 logout 语义；若有接管或自动恢复失败提示也会显示；
- 可用工具、坐标约定、完整地图 legend（含树/碎石/木桩/树莓丛/兔/鸟/狐、未知 kind 的 `E`/`?` 降级）和格内优先级；
- 状态文本可能显示本地太阳时/日照，并说明它随角色经度（东西位置）变化，而不是一个全局世界昼夜开关；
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

`terrain_changed` 默认 L1（low），仍然会**写入事件日志**，只是不会唤醒 AI（可另配规则处理花丛再生等外观变化）。事件会带上其他角色的名称、`kind`（human/ai）和 `actorId`。AI 自己的移动、AI 自己的说话不会成为自己的事件；其他 AI 的移动和说话会（对话默认只记录，见下）。

### 注意力模型与规则语义

- 等级：`0 silent`、`1 low`、`2 normal`、`3 high`、`4 special`。`wakeAt` 仍为 0–3（默认 2），只用于阈值判定。
- **每个 watcher 语义事件都先写入持久化日志，再进入注意力筛选**；低等级、silent、忽略、冷却中和重复事件都不会被丢弃（重复事件标记 `duplicateOf`）。
- `attentionRules` 是**有序数组**，从前往后匹配，第一条匹配生效；不匹配才回退当前 per-type 规则（legacy fallback）。`adventure_event_policy` 的 `attentionRules` 是整体替换，空数组 `[]` 清除全部规则（包括默认人类对话规则）。当前默认策略包含 `id=default-human-dialogue`：`when {types:["actor_said"], actorKinds:["human"]}`、`level=2`、无 script、`cooldownMs=0`；默认列表中它排在最前。需要自定义优先级时，可在整体替换的列表中把自定义规则放在它前面，或用更靠前规则覆盖，`reset` 恢复默认。
- 规则的 `when` 条件为 AND：`types`（事件类型）、`actorIds`、`actorKinds`、`terrainChange`。`terrainChange: "appearance"` 只在**仅外观变化**（例如花丛再生、可走性不变的 tile 变化）匹配；`"walkability"` 要求至少一格 `walkable` 改变。非地形事件不会匹配 `terrainChange` 条件。
- 新规则字段：`id?`、`when`、`level`（0–4）、`script?`（最多 4 个声明式动作）、`cooldownMs?`（0–300000）。
  - 若 `level < wakeAt`（且不是 4）：运行 `script`，**不通知、不唤醒**；没有 `script` 就只记录日志。
  - 若 `level >= wakeAt` 或 `level === 4`：通知 AI，**不运行自动 script**。
  - `level === 4`（special）始终通知，通知中带 `[special]` 并排在同批前面，仍受去重/冷却约束。
- `script` 的声明式动作只能是：`ignore`、`{type:"say", text:"…"}`（或 `{action:"say", text:"…"}` 输入）、`follow`、`interact`；也接受 `"follow"`/`"interact"`/`"ignore"` 字符串。按顺序执行；`ignore` 会停止后续动作；某个动作失败会记录 `ok:false` + 错误但继续后续动作。`follow` 沿用旧行为（角色事件追该角色，地形事件追最近的其他角色）；`interact` 调用服务端 `interact`（可用于花丛再生自动采摘）。script 不是任意 JS，不支持 eval/代码，仅这些声明式动作。
- 当前 per-type（legacy）回退规则：`events[type]` 的 `level` 只允许 0–3；`action` 为 `default`/`notify`/`ignore`/`say`/`follow`；未配置 `action` 时 `level >= wakeAt` 通知，否则不通知。`say`/`follow` 在内置动作中执行且不唤醒；legacy 冷却按 `worldId + actorId + 事件类型` 隔离。`rules` 仍是部分更新，`action:"default"` 清除固定动作。
- `cooldownMs` 上限为 **300000ms**，并且对通知和 script/固定动作都生效。去重和冷却分开：3 秒滑动窗口（按相同语义指纹最近一次出现时间计）内相同指纹**仍写日志**并标 `duplicateOf`（始终指向最初的原始记录），但不会重复通知或执行 script（包括固定 `say`/`follow`/`interact`）；超过 3 秒没有同指纹事件后允许再次处理。
- 严格校验并限制数量：最多 33 条 attentionRules（32 条自定义规则 + 默认人类对话规则）、每条最多 4 个 script 动作、`when` 列表有上限；非法等级/字段/动作会被拒绝。调用无参数 `adventure_event_policy` 可查看当前规则和 `retentionMaxEvents`。

### 对话事件与最近聊天

- 服务端在 view/observe 的 state 顶层提供 `chat`：该 AI 听到的最近最多 50 条公共消息（正序，每条 `{id, at, actorId, name, kind, text, x, y}`）；`id` 每世界递增，服务端按 Chebyshev 8 格听众过滤（含自己的发言）。聊天由现有 `say`/`adventure_say` 命令产生，AI 用 `adventure_say` 回复。
- watcher 的快照把 `state.chat` 按消息 id 纳入基线；每次出现**其他 actor** 的新 id，就为每条新消息生成独立的 `actor_said` 事件，payload 包含 `messageId`/`actorId`/`actor`（actorId/name/kind/x/y）/`name`/`kind`/`x`/`y`/`text`/`at`。新消息按 `chat` 正序处理；说话者即使在 5×5 移动观察半径外也照样产生事件。自己的消息只进入聊天基线，不产生自己的事件。
- **首次基线不重放**：`setAgent` 的首次观察、`adventure_login`/`adventure_get_state`/`observeState` 的工具观察会把当前 `chat` 整体记为基线，不把历史消息当新事件。重复观察同一消息 id 不会重复产生事件；绑定角色自己移动时仍刷新 actor/terrain 基线（不改变 actor_moved/entered/left 语义），但同一观察里的新聊天不会丢。语义指纹对 `actor_said` 用 type+messageId+actorId+self（不含 text/at/revision），所以不同 message id 是不同事件，重复同 id 才会走 3 秒去重并标 `duplicateOf`。
- **默认唤醒**：当前默认 v4 policy 中，per-type `actor_said` 默认 `level=1`（其他 AI 发言只记录日志、不唤醒）；`attentionRules` 包含 `default-human-dialogue`，把附近 **human** 的 `actor_said` 匹配为 L2/normal（`wakeAt` 默认 2，因此通知 AI）。旧 v2/v3 策略文件不迁移，按无效处理并使用默认策略（见连接方式/策略库说明）。自定义规则若先匹配仍按首条生效；`attentionRules: []` 或整体替换会连默认规则一起替换，`reset` 恢复默认。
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

打包/冻结版本默认把数据放在 `Documents\YamAdventure\saves\`。插件在源码会话不存在时会回退该目录（以及 OneDrive 下的 Documents 候选）；可用 `YAM_ADVENTURE_DATA_DIR` 或 `YAM_ADVENTURE_SESSION_FILE` 指定自定义位置；事件日志目录可用 `YAM_ADVENTURE_EVENT_LOG_DIR` 单独覆盖；账号凭据文件可用 `YAM_ADVENTURE_ACCOUNT_FILE` 覆盖（默认 `adventure-plugin/data/account.json`）。

### API v6（二进制 MessagePack）

- 所有游戏 HTTP 请求/响应**体**统一为 `Content-Type: application/x-msgpack` 的标准 MessagePack 二进制；请求同时发送 `Accept: application/x-msgpack`，用 `response.arrayBuffer()` 读出后解包。不是 JSON，也没有 JSON 回退。`saves/session.json` 仍按原样用 JSON 读取。
- 零依赖编解码在 [`lib/wire.js`](lib/wire.js)：`packWire(value) -> Uint8Array`、`unpackWire(bytes) -> value`（同时导出 `WIRE_CONTENT_TYPE`、`MAX_WIRE_DEPTH=64`）。支持 null/bool、最短 int/uint 8/16/32/64、float64（也能解 float32）、UTF-8 fix/8/16/32 字符串、fix/16/32 数组和仅字符串 key 的 fix/16/32 map。拒绝非字符串/重复 map key、非有限 float（NaN/Infinity）、不支持的 JS 类型、截断/尾随/过深数据；解码 64 位整数超出 JS 安全整数范围会明确报错；整数编码要求 JS safe integer。
- query strings、`Authorization`、`X-Adventure-World`、请求/响应业务字段形状都不变；错误体同样是 binary，仍为 `{ok:false,error:{code,message}}`（工具仍保留 error.code/message/status/currentWorldId 等映射）。空 POST body 仍可不发送 Content-Type（服务端视为 `{}`）；非空 body 一定打包。
- 会话文件 `apiVersion` 必须是 **6**；API v5 及更旧版本不再支持，插件会报告 unsupported API version。会话文件还提供 `startedAt`、`joinCode`（每次服务器启动随机；可固定，仅供首次注册）、`presenceGraceSeconds`（默认 30）等字段。所有端点（world、view、observe、账号、commands 等）统一走这个二进制 `_request` 路径。

游戏服务端提供：

- `GET /api/world`：世界元数据和全部角色。
- `GET /api/world/view?center=<actorId>&width=&height=`：完整视野，需对应 controller token 或 host token。
- `GET /api/world/observe?center=<actorId>&radius=<n>&since=<revision>&waitMs=<ms>`：紧凑观察与长轮询；watcher 用 host token，故意不发送世界头以发现切换。
- `POST /api/accounts/register` `{joinCode,name,password,kind:"ai"}`：首次注册（201），创建该账号在本世界唯一的 AI 角色，返回 controller token、`resumeToken` 等；需要当前 join code。
- `POST /api/accounts/login` `{name,password}`：密码登录，轮换 `resumeToken` 并返回新 controller；接管旧 controller。
- `POST /api/accounts/resume` `{resumeToken}`：持久 token 自动恢复；不轮换 token，返回同一角色并接管旧 controller。
- `POST /api/accounts/logout`（controller token）：立即隐藏角色、撤销 controller 和 resume token。
- `POST /api/accounts/heartbeat`（controller token）：刷新在线状态；已隐藏的角色可由此恢复。
- `POST /api/actors/<actorId>/commands`：controller token 执行 `move` / `say` / `interact` / `use_item` / `rest` / `sleep` / `inventory` / `inventory_move`。
- 账号成功响应包含 `ok`、`apiVersion: 6`、`token`、`controllerId`、`resumeToken`、`resumeRevision`、`actor`、`worldId`、`worldName`、`generator`、`seed`、`revision` 等。错误仍是 `{ok:false,error:{code,message}}`；账号错误码包括 `INVALID_JOIN_CODE`、`ACCOUNT_EXISTS`、`INVALID_CREDENTIALS`、`INVALID_RESUME_TOKEN`、`ACCOUNT_OFFLINE`、`ACCOUNT_REQUIRED`。
- `POST /api/controllers` 只保留给非账号角色/人类客户端；**账号角色不能用 host token 创建或认领**（服务器返回 `ACCOUNT_REQUIRED`）。插件已删除 `joinNew`/`claimActor` 和 `adventure_join`。

`X-Adventure-World` 不匹配时，工具调用在读写前返回 `409 WORLD_MISMATCH`。插件只对当前 world 的绑定产生自动事件；切换世界后不会自动接管新世界。

## 行为与限制

- 每个账号在每个世界恰好一个 AI 角色，由 register 创建；没有“删除账号/角色”工具。logout 只隐藏角色并撤销凭据，角色仍随世界存档保留。
- 多个账号/多个 AI 可以同时存在于一个世界，每个账号的 controller 和每个对话的事件策略、watcher、心跳是独立的。同一账号同时只有一个对话持 controller（新对话接管；旧对话不会自动反抢）。
- 服务器重启后，账号角色初始隐藏，直到新对话自动 resume、密码 login 或心跳恢复；resume token 随世界存档保留。若服务器重启后另有存活对话已接管 controller，其他对话不会自动再抢。
- `INVALID_RESUME_TOKEN`（被 logout 或密码 login 轮换）会清除本地凭据并提示 `adventure_login`；`ACCOUNT_OFFLINE` 会先由服务层 heartbeat 恢复再重试普通 controller 请求。其他永久错误不会导致自动创建角色。
- 没有自动巡逻、通用寻路或独立事件循环中的任意脚本动作；attentionRules 的 `script` 只有声明式 `ignore`/`say`/`follow`/`interact`，不执行任意 JS。
- 事件日志只在插件运行时记录，停机期间不能补录；超过 `retentionMaxEvents` 的旧记录会按保留上限裁剪（默认 500）。
- 没有游戏内呼叫按钮；只有 `adventure_*` 工具可以读取和操作 AI 角色。
- 插件不启动或关闭游戏，也不启动世界管理界面。
