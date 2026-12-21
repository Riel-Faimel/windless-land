# 冒险世界 · 多世界管理 · 服务端 / 客户端分离

这是冒险游戏的原型：程序化生成“空地”世界，按需生成区块并保存；一个 AI 同伴可以加入世界，和人类一起移动。程序现在分成三个独立部分：

- **管理界面**（`python -m adventure`）：像 Minecraft 的世界列表，列出存档、显示种子和最后游玩时间，并负责新建/删除世界和启动/停止进程。
- **服务端**（`python -m adventure.server`）：唯一持有可变 `World` 和存档的进程，在回环地址上提供 HTTP API。
- **客户端**（`python -m adventure.client`）：**Python + PySide6 桌面窗口**，只通过 HTTP 读取世界视图并发送方向键移动；它不直接读写存档。

管理界面选中一个世界并点击“启动世界”后，才会拉起该世界的服务端和客户端。由管理界面启动的客户端关闭时会请求本地服务端保存并退出；管理界面会在整个过程中监控两个进程，并可以手动“停止世界”。

AI 通过配套的 DSH Host 插件 `@local/yam-adventure`（[`adventure-plugin/`](../adventure-plugin/README.md)）连接同一个服务端的 AI API，加入、观察、移动和说话。加入后，同伴周围两格内的变化会作为自动事件唤醒绑定的 AI。控制者绑定到 `agentId + worldId`：同一世界重启自动续接，换世界时会丢弃旧世界的事件基线并要求重新 `adventure_join`。

![世界管理界面：选择世界后启动服务端与客户端](../docs/screenshots/adventure-world-list.png)

![AI 同伴和对话气泡](../docs/screenshots/adventure-worldgen-ai.png)

金色小精灵是加入后的 AI 同伴，气泡显示它说的话；蓝色旅人是人类。无 AI 的干净视图：[adventure-worldgen.png](../docs/screenshots/adventure-worldgen.png)；区块边界调试视图：[adventure-worldgen-chunks.png](../docs/screenshots/adventure-worldgen-chunks.png)。

## 当前完成的内容

- **Minecraft 式世界列表**：管理界面扫描 `saves/worlds/<目录>/world.json`，同时把旧单存档 `saves/adventure.json` 显示为一个世界。列表显示世界名称、种子、位置、区块数、同伴和最后游玩时间；可以新建世界（名称 + 可选种子）、删除世界、刷新列表。名称、种子和文件不匹配的存档会标成“无法读取”但可以删除。
- **选中才启动服务端/客户端**：启动界面本身不会加载世界。点击“启动世界”后，`LocalGameSession` 启动独立服务端进程，等它写出 `saves/session.json` 和随机 token，再启动客户端进程。管理界面显示“服务端/客户端运行中”，可以“停止世界”；关闭管理界面会先确认再停止它们。
- **两套连接共用同一会话发现文件**：服务端写 `saves/session.json`；客户端用它找到端口和 token，AI 插件也读取它。AI API 仍为 v2；桌面客户端有单独的 `clientApiVersion: 1` 和 `/api/client/*` 路由。管理界面可以请求 `/api/shutdown` 正常停服，服务端会先保存世界再退出。
- **稳定的世界身份**：每个世界存档保存一个 `worldId`（新建世界生成 UUID；旧格式存档没有该字段时，根据路径、种子和创建时间派生稳定的 UUID，并在下次保存时固定下来）。服务端把 `worldId` 和世界名写入会话、AI 状态、紧凑观察和事件；客户端状态也带这两个字段。
- **种子世界**：种子是一个字符串（例如 `tongtu`），先稳定哈希为 64 位整数；同一粒种子、同一区块坐标永远生成同样的区块。
- **Minecraft 式按需生成**：区块大小 `16 × 16`，只生成视口覆盖到的区块；不预生成全世界，也不在启动时一次性算完整张地图。
- **算出来的区块马上存盘**：每个新区块立即写入 JSON 存档；人类和 AI 的位置、步数也在移动后自动保存。重新打开时，存档里的区块原样恢复，缺失的区块再用种子生成。
- **目前只有“空地”一种地形**：所有格子都可走。
- **可肉眼验证的种子纹理**：为了让空地图上能看出滚动和种子差异，每个空地格子有一个 `0..3` 的地表纹理编号，由种子和世界坐标决定；它只影响显示，不改变“空地”这个地形类型。纹理编号和地形一起存档。
- **图形化 2D 视图**：程序化草地瓦片（不同草色、草叶、小花、碎石）、带提灯的蓝色旅人角色、暖光与暗角。
- **AI 同伴**：加入后显示为金色小精灵，带名字标签；说话时出现深色圆角气泡和名字标题；离开视口时在地图边缘显示名字指示条。人类和 AI 不能站在同一格；被同伴挡住时底部会短暂提示。
- **AI 工具与控制器提示词**：五个 `adventure_*` 工具让 AI 读取双方位置/局部地图、移动、说话和管理事件策略。AI 通过 `adventure_join` 成为控制者后，插件会只给这个智能体注入一段系统提示词（工具用法、坐标、事件等级、固定动作和当前策略）；它不会清空该会话已有历史，若要彻底分离角色控制，建议用一个新的 DSH 会话加入。
- **附近变化事件与策略**：插件用紧凑观察检查同伴周围 5×5，把变化拆成 `human_entered`、`human_left`、`human_moved`、`terrain_changed`，并按 AI 可修改的规则处理。默认 `wakeAt=2`：进入/离开/地形变化唤醒，范围内走动静默；规则也可以改为总是唤醒、忽略，或执行固定的 `say`/`follow` 动作。固定处理在插件内执行，不占用模型回合；通知只带摘要和双方位置，不附完整地图。AI 自己的移动、完全在范围外的人类移动，以及说话/改名不会触发。
- **本地会话 API v2**：服务端启动时在 `127.0.0.1` 上绑定随机端口，并把端口、`apiVersion: 2`、`clientApiVersion: 1`、会话 token、`worldId`、世界名称/种子和存档路径写入 `saves/session.json`；正常停服时删除该文件。AI 路由仍是 `GET /api/state`、`GET /api/observe`（紧凑 5×5 和 `revision` 长轮询）、`POST /api/join`、`/api/move`、`/api/say`；`/api/state` 和 `/api/observe` 现在额外返回 `worldId`、`worldName`，并声明 `world.identity` 能力。AI 请求可带 `X-Adventure-World`；如果和当前服务端世界不一致，服务端会在读写前返回 `409 WORLD_MISMATCH`。客户端路由是 `GET /api/client/state` 和 `POST /api/client/move`；服务端还可以通过 `POST /api/shutdown` 被管理界面请求停服。只走本机回环，不开放局域网。
- **桌面客户端不持有世界**：客户端进程通过 `RemoteWorld` 获取以人类为中心的完整视口（服务端额外多取两格供镜头动画使用），并发送方向键移动；它缓存瓦片供绘制，不导入或打开 `World`。滚动、行走动画、同伴气泡和 HUD 由此保持原样，但所有状态都由服务端决定。
- **现代 HUD**：顶部显示世界名称、种子、位置、当前区块和已生成数量；`区块边界`、`?` 两个按钮；底部显示操作提示和“服务端存档”路径。新建世界已经移到管理界面。
- **方向键移动**：上下左右逐格移动；人类保持在视口中心，世界向反方向滚动。视口随窗口大小变化；AI 通过工具移动后，客户端用约 120ms 的同步轮询更新同伴位置和对话气泡。
- **走路动画**：人类和 AI 的显示位置用平滑缓动移到新格子（单格约 0.16 秒；AI 一次跨多格时按距离延长，最多约 0.55 秒）；人类走动时世界平滑滚动，旅人有步伐起伏、脚部交替和提灯摆动，金色小精灵会随移动轻轻浮动。动画只改变画面，碰撞、存档和工具结果在移动时立即生效；角色停下后重绘计时器自动停止。
- **调试/控制**：
  - `C` 或顶栏 `区块边界`：显示/隐藏区块边界和区块坐标；
  - `F1` 或 `?`：操作说明；
  - `Ctrl+Q`：退出客户端。
- **自动存档**：服务端负责写存档；新建世界保存在 `saves/worlds/<世界目录>/world.json`，旧单存档 `saves/adventure.json` 仍会出现在列表中。AI 同伴的位置和步数也在存档里，说话气泡不保存。Windows 上替换存档时如果目标被短暂占用，会自动重试几次；如果仍失败，完整的新存档内容会保留在同目录的 `*.tmp`，不会静默删掉。
- **存档格式 version 4**：在 `name` 之外新增 `worldId`，并作为世界身份的唯一来源；保留 `format 1/2/3` 的读取迁移，旧世界没有世界名时使用种子，没有 `worldId` 时派生稳定 UUID；下一次保存统一升级为 `format 4`。生成器版本不匹配仍直接报错，不保证未来版本兼容。
- **AI 控制者只对一个世界生效**：插件绑定文件保存 `{agentId, worldId}`。`adventure_join` 绑定当前世界；之后 `adventure_get_state`/`move`/`say` 带上 `worldId`，其他世界会拒绝。切换世界时 watcher 清空 5×5 基线和游标、丢弃排队中的旧事件，直到重新 `adventure_join`；同一 `worldId` 的服务端重启则保留绑定并自动续接。
- **客户端/服务端协议 v1**：`saves/session.json` 里 `apiVersion` 专供 AI API，`clientApiVersion` 专供桌面客户端。客户端只使用 `GET /api/client/state` 和 `POST /api/client/move`；会话文件同时声明了 `client.view`、`client.move` 等能力，方便以后扩展桌面协议而不改变插件使用的 AI API。

## 运行

在仓库根目录执行：

```powershell
python -m adventure
```

这会打开**管理界面**，而不是直接进入世界。在列表中选择一个世界并点击“启动世界”，管理界面才会启动服务端和客户端。新建世界会创建独立目录 `saves/worlds/<世界目录>/world.json`；旧的 `saves/adventure.json` 仍会列在列表里。

其他方式：

```powershell
# 直接运行一个世界的服务端（管理界面底层使用的命令）
python -m adventure.server --save saves\worlds\<世界目录>\world.json

# 连接当前运行的服务端并打开客户端窗口
python -m adventure.client
# 也可以显式指定服务端会话文件
python -m adventure.client --session saves\session.json

# PowerShell 包装脚本（同样打开管理界面）
.\scripts\run-adventure.ps1
```

规则：

- 管理界面一次只运行一个世界；启动前会检查已有服务端，避免覆盖别的会话。
- 由管理界面启动的客户端带 `--stop-server-on-exit`：关闭客户端后，本地服务端会保存并停止，`saves/session.json` 被删除。管理界面本身会继续显示世界列表。单独启动的 `python -m adventure.server` 则会一直运行，直到收到 `POST /api/shutdown` 或 Ctrl+C。
- 管理界面的“停止世界”会先关闭客户端，再请求服务端保存并退出。关闭管理界面时如果世界还在运行，会先弹出确认。
- 游戏客户端已经不提供新建/切换世界；这些操作都在管理界面进行。世界名称最多 48 个字符，种子留空时随机生成。
- 两个进程都只绑定本机回环地址；当前不支持局域网或公网连接，也不支持多个客户端同时进入同一个世界。

依赖：Python 3.13 + 本机已安装的 PySide6（Qt 6.9.1）。世界核心、HTTP API、进程管理、存档和管理界面只使用标准库 + PySide6；DSH 同伴插件运行在 DSH 进程中，只使用 Node 内置模块。

### 让 AI 加入

1. 执行 `python -m adventure`，在管理界面选中世界并启动。
2. 在本 DSH 会话里让 AI 加入，例如说“加入游戏”或“来我旁边”。
3. AI 调用 `adventure_join`；如果没有同伴，它会在人类旁边的空格出现；之后可以调用 `adventure_get_state`、`adventure_move`、`adventure_say`、`adventure_event_policy`。成功加入后，该智能体会被绑定为控制者和事件接收者，插件会只给它注入角色操作提示词。事件默认按策略过滤：进入/离开和地形变化唤醒，范围内走动默认不打断；AI 可以修改策略。
4. 关闭客户端窗口会停止由管理界面启动的本地服务端，`saves/session.json` 随之消失；下次从世界列表重新启动同一个世界，同一 `worldId` 会自动重新连接，不需要再次 `adventure_join`，同伴位置从存档恢复。如果改启动另一个世界，旧绑定不会接管它，AI 必须重新 `adventure_join`。
5. 旧版 `binding.json`（只有 `agentId`、没有 `worldId`）会被新版插件视为无效，需要做一次新的 `adventure_join`。

插件源码和安装目录在 [`adventure-plugin/`](../adventure-plugin/README.md)，包名 `@local/yam-adventure`。如果换到新的 DSH profile，需要把该本地目录作为 bundle 安装并启用；游戏本身不会自动安装或启动插件。

## 打包发布：单文件 exe 与 MSIX

发布版可以打成**一个 PyInstaller 单文件可执行程序**；管理器、服务端、客户端仍然是三个逻辑进程，只是由不同的启动参数区分：

```powershell
# 构建；-Msix 会额外在 dist\msix 准备 MSIX 所需的布局
powershell -ExecutionPolicy Bypass -File .\scripts\build-adventure-exe.ps1 -Msix
```

产物：

```text
dist\YamAdventure.exe
dist\msix\
├─ AppxManifest.xml
├─ YamAdventure.exe
└─ Assets\
```

- 双击 `YamAdventure.exe` 打开管理界面；管理界面内部用 `YamAdventure.exe server ...` 和 `YamAdventure.exe client ...` 启动子进程。源码运行仍然使用 `python -m adventure[.server|.client]`。
- 冻结版本不再写入安装目录，而是写入 `Documents\YamAdventure\saves\`（Windows）；可用 `YAM_ADVENTURE_DATA_DIR` 改数据根目录，`YAM_ADVENTURE_SESSION_FILE` 改会话文件。源码运行仍使用仓库的 `saves/`。
- MSIX 清单在 [`packaging/msix/AppxManifest.xml`](../packaging/msix/AppxManifest.xml)，使用 `Windows.FullTrustApplication` 和 `runFullTrust`。用 MSIX Packaging Tool 或 MakeAppx 打包前，请把 `Identity/@Publisher` 改成签名证书的主题，并按发布渠道调整 `Identity/@Name`。图标和磁贴资源由 `scripts/adventure-packaging-assets.py` 生成。
- DSH 插件会依次寻找源码目录的 `saves/session.json`、`Documents\YamAdventure\saves\session.json`（以及 OneDrive 下的 Documents 候选）；使用自定义数据目录时，请在 DSH 进程设置 `YAM_ADVENTURE_SESSION_FILE`。
- 单文件构建需要 `PyInstaller`；重新生成图标需要 `Pillow`。详细步骤见 [`packaging/msix/README.md`](../packaging/msix/README.md)。

## AI 同伴与工具

| 工具 | 作用 |
|---|---|
| `adventure_join` | 以 AI 同伴身份加入当前世界，并把调用它的智能体绑定为 `{agentId, worldId}` 控制者；同一世界重启自动续接，换世界会拒绝其他控制工具直到再次 join。如果还没有同伴，就生成在人类旁边的空格，新同伴默认叫 `DeepSeek`。已有同伴则复用并保留名字；显式传不同的 `name` 才会改名。 |
| `adventure_get_state` | 读取双方位置、方向/距离和局部地图。地图标记 `A` 是 AI 同伴，`H` 是人类，`.` 是可走地面，`#` 是不可走地面。 |
| `adventure_move` | 移动同伴。`dx` 为东西方向（`-1` 西、`+1` 东），`dy` 为南北方向（`-1` 北、`+1` 南），`steps` 为重复步数（1–30，默认 1）。遇到地形阻挡或人类所在格会提前停下。 |
| `adventure_say` | 让同伴在游戏窗口里说话，人类会看到一个约 8 秒的对话气泡。最多 160 个字符。 |
| `adventure_event_policy` | 读取或修改事件规则：等级、唤醒阈值、固定 `say`/`follow`/`ignore` 动作和冷却时间；要求调用者是当前控制者。 |

- AI 可以通过工具读取人类相对自己的方向（例如 `1 tile west`）；AI 自己移动需要调用工具，策略里的固定 `follow` 动作则由插件执行移动。
- AI 的普通回复只出现在 DSH 对话里；只有调用 `adventure_say` 或策略里的固定 `say` 动作才会在游戏窗口中显示气泡。
- 人类方向键只能上下左右；AI 的 `dx`/`dy` 可以组合为斜向移动。
- 当前每个世界只有一个 AI 同伴；人类和同伴不能进入对方所在格。移动撞到对方时停下并返回原因。
- `adventure_get_state` 会为局部视图补齐缺失区块，因此可能按需生成并写入存档；它不会移动角色，但并非严格只读。
- AI 状态和自动事件带世界名与 `worldId`。只有绑定到当前运行世界的智能体能使用 `adventure_move`、`adventure_say` 和 `adventure_event_policy`；带旧 `worldId` 的请求会被服务端以 `409 WORLD_MISMATCH` 拒绝，并提示重新 `adventure_join`。

### 附近变化事件

- 范围是切比雪夫距离 ≤ 2，即 AI 同伴中心的 5×5 格；变化被拆成 `human_entered`、`human_left`、`human_moved`、`terrain_changed` 四种类型。当前实际会触发的人类事件是走动，地形类型留给以后加入可变地形。
- 每次成功 `adventure_join` 都会把调用它的智能体绑定为当前 `worldId` 的控制者和事件接收者；之后新的 join 会接管。绑定文件记录 `{agentId, worldId}`，旧版缺少 `worldId` 的绑定会失效。策略保存在 `adventure-plugin/data/event-policy.json`，由 `adventure_event_policy` 读取/修改。
- 默认规则：`wakeAt=2`；进入（2）、离开（3）、地形变化（2）唤醒，范围内移动（1）静默。AI 可以给事件类型设置等级、`notify`/`ignore`/`say`/`follow` 固定动作以及冷却时间。固定动作由插件执行，不唤醒模型。
- 只有策略决定唤醒的事件才会通过 DSH 智能体 followup 发一条紧凑消息；消息头包含世界名称、`worldId` 和 revision，正文包含事件类型、等级、位置变化和双方位置，不附完整地图。AI 忙碌时排到下一回合，空闲时可被唤醒。
- 不触发：AI 自己的移动、人类完全在范围外移动、说话/改名。AI 调用 `adventure_join`、`adventure_get_state`、`adventure_move` 后，返回的状态会刷新监听基线，并清理尚未投递的旧事件。
- 世界切换时，watcher 清空旧世界的 5×5 基线和 revision 游标，插件同时清理旧世界尚未投递的排队事件；旧控制者不能继续收事件或操作新世界。切换到另一个世界后必须重新 `adventure_join`。重新启动同一个 `worldId` 时绑定和基线保留，会自动续接。
- 系统提示词只输出给当前绑定控制者，包含操作说明、事件类型/等级、固定动作和当前策略；它不会清空该会话已有的对话历史。若要把角色控制和开发对话完全分开，可在新的 DSH 会话中让 AI 加入。

服务端 API 按用途分为两组，请求都必须携带 `Authorization: Bearer <session token>`：

- **AI API v2**：`GET /api/state`、`GET /api/observe`、`POST /api/join`、`POST /api/move`、`POST /api/say`。`GET /api/state` 返回完整局部视图；`GET /api/observe` 返回双方位置和 5×5 紧凑区域，并支持按 `revision` 长轮询。两个状态响应都包含 `worldId`、`worldName`。AI 请求可以带 `X-Adventure-World: <worldId>`；和当前世界不一致时返回 `409 WORLD_MISMATCH`，不会读取或修改世界。完整说明见插件 README。
- **桌面客户端协议 v1**：`GET /api/client/state?width=<列>&height=<行>` 返回以人类为中心的完整视口、双方位置、同伴气泡、世界名称和存档路径；`POST /api/client/move` 接收 `dx`、`dy` 和视口尺寸，返回是否移动、被什么阻挡以及新状态。客户端视图上限为 161×101 格，客户端实际请求会比窗口可视区域多取两格，供镜头动画使用。
- **管理操作**：`POST /api/shutdown` 只在服务端进程启用回调时可用，管理界面用它请求服务端保存并退出；普通请求不会停止服务。只会返回 `worldId`/`worldName` 的新增字段，不影响仍在使用旧字段的插件。

## 生成与存档说明

### 区块生成

- 世界是无限的，坐标是整数 `(x, y)`；`x` 向右增大，`y` 向下增大。
- 新世界的人类出生在 `(0, 0)`；已有存档继续使用存档中的位置。AI 第一次加入时生成在人类旁边的空格。
- 区块坐标 `(cx, cy)` 覆盖世界坐标 `x ∈ [cx·16, cx·16+15]`、`y ∈ [cy·16, cy·16+15]`。
- 生成一个区块只读取种子和该区块坐标，不依赖其它区块是否先被访问。
- 当前地形生成器 `empty-v1` 的每个格子写入一个 `0..3` 的纹理编号；`0..3` 都属于唯一地形 `empty`。以后加地形时，可以把编码改为 `地形 × 16 + 纹理`。
- 视口由窗口尺寸决定；人类在屏幕上的格子是 `(cols // 2, rows // 2)`，所以视口不一定恰好关于人类对称。AI 的状态视图固定为以 AI 为中心的 `21 × 11` 网格。远端客户端的视口始终以人类为中心，并额外请求两格边缘。

### 存档示例

```json
{
  "format": 4,
  "worldId": "5a0f6e1e-1d6f-4f8f-9a5e-3e2a7c6d9b10",
  "name": "北境营地",
  "generator": "empty-v1",
  "seed": "tongtu",
  "chunkSize": 16,
  "player": { "x": 0, "y": 0, "steps": 0 },
  "companion": { "name": "DeepSeek", "x": 1, "y": 0, "steps": 0 },
  "chunks": {
    "0,0": {
      "tiles": [
        [2, 0, 1, 0, 3, 0, 0, 1, 0, 0, 2, 0, 1, 0, 0, 0],
        [0, 1, 0, 0, 0, 2, 0, 0, 3, 0, 0, 1, 0, 0, 2, 0]
      ]
    }
  }
}
```

实际存档每块有 16 行、每行 16 个数字；这里为缩短示例只展示前两行。`companion` 可以是 `null`（还没有 AI 加入）。首次加入后，AI 的步数也会累计。AI 说话的气泡是临时的，不写入存档。`worldId` 是 AI 绑定的稳定世界身份，不随服务端重启或文件保存次数变化。存档按区块坐标排序键，使用临时文件 + `os.replace` 原子写入。

读档时：

1. 校验 `format`（当前支持 1、2、3 和 4）、`generator`、`chunkSize`、种子、玩家数据；`format 2+` 会校验 `companion`，`format 3+` 校验 `name`，`format 4` 要求 `worldId`；
2. 存档中的区块数据直接使用，**不会重新生成**覆盖它；
3. 只有之后访问到、而存档里不存在的区块才从种子生成并追加保存；
4. `format 1` 没有同伴字段，读取后视为还没有 AI 加入；旧格式没有 `name` 时使用种子作为显示名，缺少 `worldId` 时根据存档绝对路径、种子和 `createdAt` 派生稳定 UUID；下一次保存统一写成 `format 4`。

### 测试与验证

```powershell
.\scripts\test-adventure.ps1          # Python：世界、API、离屏 UI
.\scripts\test-adventure-plugin.ps1   # Node：事件、watcher、工具层、绑定和 HTTP 适配器

# 或直接运行 Python 测试
python -m unittest discover -s adventure/tests -v

# 重新生成游戏客户端文档截图（离屏；使用独立的 saves/adventure-demo.json）
python scripts/adventure-screenshot.py
```

当前测试：

- **Python 74 项**：
  - 生成核心与存档 26 项：同一种子/区块的确定性；不同种子纹理不同；新世界初始无区块；31×17 视口只生成相交的 4 个区块；再次计算不重复生成；负坐标和取模正确；读取存档时已保存区块优先；存档往返；`open_or_create` 默认续档、`force_new` 才覆盖；坏 JSON/格式/生成器版本/区块数据被拒绝；非法移动参数被拒绝；AI 同伴加入、移动、碰撞、重命名和保存；`format 1/2/3` 读档迁移；旧格式缺少名称时用种子；旧格式缺少 `worldId` 时派生确定性 UUID 并回写；`format 4` 缺少 `worldId` 被拒绝；世界名称/ID 校验与 round trip；超长种子默认名称截断到 48 字符；说话是否过期；AI/API 与客户端快照字段；以人类为中心的客户端视口；移动结果中的精确阻挡原因；Windows 替换被短暂占用时重试；替换持续失败时保留完整 `.tmp` 新存档。
  - 管理者与接口 7 项：`ManagedObject` → `Chunk`、`Actor` → `Human`/`Companion` 的接口/继承关系；角色校验；区块管理器的懒惰生成与只读映射；`ActorManager` 的移动结果、地形探测、碰撞、加入/改名/语音；`World` 通过组合持有两个管理器。
  - 本地 API 9 项：会话文件（AI API v2、客户端协议 v1、`world.identity`、capabilities、`worldId`）和 Bearer 校验；加入、移动、说话；重复加入保留名字；客户端视图/移动路由与阻挡原因；`/api/state`、`/api/observe` 和客户端状态带世界身份；带错误 `X-Adventure-World` 的 GET/POST 在读写前返回 `WORLD_MISMATCH`；`/api/shutdown` 仅由宿主启用；参数校验和未知路由；世界替换后 API 跟随新世界；停服后移除会话文件；紧凑观察长轮询与超时。
  - 远端客户端 6 项：从会话文件发现服务端、读取状态、推动人类并看到 AI 变化；带 token 的停服请求；缺失/错误版本会话文件；已有服务端时管理进程拒绝重复启动；冻结版本使用 `server`/`client` 子命令；冻结版本停止子进程时终止整棵进程树。
  - 应用路径 4 项：源码模式默认仓库 `saves/`；`YAM_ADVENTURE_DATA_DIR` / `YAM_ADVENTURE_SESSION_FILE` 覆盖；冻结版本的用户数据目录；冻结版本应用根目录为 exe 所在目录。
  - 世界目录与目录级存档 5 项：空目录；创建/列出目录式世界；旧单存档列出和删除；损坏世界仍可见但不能启动；删除整个世界目录且拒绝删除其他路径的存档。
  - 离屏管理界面 6 项：世界列表、选择和详情按钮；空/损坏列表禁用启动；新建世界对话框校验；新建后自动选中；删除确认；启动/停止时按钮和会话状态切换。
  - 离屏游戏 UI 11 项：方向键移动并自动保存；跨区块生成并落盘；`C` 键与按钮同步；AI 同伴和气泡离屏渲染、轮询刷新；人类被同伴挡住时的提示；移动插值与动画结束；人类和 AI 的走路动画启动、绘制与停止；真实 HTTP 链路下方向键推动服务端世界；服务端侧 AI 变化通过轮询进入客户端。
- **Node 插件 55 项**：
  - 工具层 12 项：五个工具注册与文本输出；地图/方向/世界身份渲染；未加入时的提示；join 绑定 `{agentId, worldId}`；join 拒绝没有 `worldId` 的服务端；`adventure_move`/`say`/策略的参数校验；未绑定或绑定到其他世界时拒绝控制；被人类/地形阻挡时的说明；异步控制器世界校验。
  - 事件识别与格式 9 项：5×5 快照范围（完整视图和紧凑观察两种）；进入/离开/范围内移动；忽略 AI 自己移动；人类范围外移动不触发；范围外地形变化不进入事件；类型拆分；带世界名和 `worldId` 的紧凑事件文本。
  - 事件策略与固定动作 16 项：默认等级与阈值；策略校验；部分规则更新；固定/通知/忽略/冷却决策；`say` 与 `follow` 本地执行并携带世界约束；固定动作抑制唤醒；跟随算法和步数预算；冷却按世界隔离。
  - 事件 watcher 5 项：事件不重复；自身移动不唤醒；紧凑观察长轮询游标；不同世界切换时清旧基线、只在绑定世界恢复后继续；观察刷新和断线重试后仍能投递。
  - 绑定持久化 1 项：`{agentId, worldId}` 往返、旧版本和缺 `worldId` 文件无效、坏 JSON 处理。
  - 策略持久化 1 项：策略往返、缺省补全、坏 JSON/非法规则拒绝。
  - HTTP 适配器 8 项：读取会话文件、带 token 请求本地 API、解析响应；发送/保留 `X-Adventure-World` 和 `WORLD_MISMATCH`；API v2 紧凑长轮询与 v1 回退；冻结版本会话路径回退；缺失/损坏/错误应用/错误版本会话文件；API 错误状态；连接错误。
  - 队列与提示词 3 项：仅清理 Adventure 来源的排队事件；控制提示词包含世界绑定、切换语义和自包含事件约束；当前策略与固定动作摘要。

UI 测试强制使用 `QT_QPA_PLATFORM=offscreen`，不会弹出窗口。Node 测试使用 Node 内置测试运行器和一个进程内 mock HTTP 服务，不需要真实游戏在运行。本次还在临时世界上实测了世界绑定：旧 v1 绑定被忽略，`adventure_join` 写入 `{agentId, worldId}`；停止并重启同一世界后 `adventure_get_state` 仍直接可用；启动不同 `worldId` 的世界后 `adventure_get_state`/`adventure_move` 返回 `WORLD_MISMATCH`，重新 `adventure_join` 后绑定切换成功。单文件构建也在 Windows 上通过管理界面实际启动/停止了世界：管理器拉起冻结的服务端和客户端，停止后没有残留子进程；server 子命令还单独验证了会话写入、API 响应和 shutdown 退出。固定 `say`/`follow` 动作、排队事件清理和事件策略由 Node 测试覆盖。

## 代码结构

```text
adventure/
├─ managed.py                被管理者接口 ManagedObject（kind / to_dict）
├─ terrain.py                地形编码、Chunk（ManagedObject）、ChunkManager
├─ actors.py                 Actor（ManagedObject）→ Human / Companion；ActorManager、TerrainProbe
├─ errors.py                 核心异常类型
├─ seeds.py                  种子规范化与哈希
├─ validation.py             共享整数校验
├─ paths.py                  源码/冻结版本的存档、会话和日志路径
├─ world.py                  World 顶层管理者、存档 format 4、worldId、AI/客户端快照、兼容性 re-export
├─ world_store.py            世界目录发现、旧单存档兼容、新建/删除
├─ api.py                    回环 HTTP：AI API v2、客户端协议 v1、世界约束、停服回调、会话 token 文件
├─ server.py                 独立服务端进程：持有 World，等待管理界面停服
├─ client.py                 RemoteWorld 远端代理与客户端进程入口
├─ processes.py              LocalGameSession：启动、等待、监控、停止服务端/客户端子进程
├─ launcher.py               MC 式世界列表、管理界面与“启动世界/停止世界”
├─ ui.py                     PySide6 游戏客户端窗口：瓦片/角色/AI 同伴/气泡、HUD、输入与同步
├─ entrypoint.py             单文件 exe 的 manager/server/client 模式和冻结日志
├─ __main__.py               管理界面入口：python -m adventure
├─ tests/
│  ├─ test_world.py          生成、存档、名称、worldId、AI 同伴、客户端快照测试
│  ├─ test_managers.py       接口/继承树、ActorManager、ChunkManager、World 组合测试
│  ├─ test_api.py            AI API、客户端路由、世界约束、停服协调与会话文件测试
│  ├─ test_world_store.py    世界目录列表、创建和删除测试
│  ├─ test_client.py         RemoteWorld、会话发现、重复启动保护与冻结子进程测试
│  ├─ test_paths.py          源码/冻结数据目录与环境变量覆盖测试
│  ├─ test_launcher.py       离屏管理界面与世界列表交互测试
│  └─ test_ui.py             offscreen Qt 交互、远端 HTTP 与渲染测试
├─ ARCHITECTURE.md           管理者/被管理者模式、进程分离与扩展说明
└─ README.md
adventure-plugin/             DSH Host 插件（@local/yam-adventure）
├─ index.js                  工具注册、智能体绑定、系统提示词、策略/事件调度和生命周期
├─ lib/
│  ├─ game-service.js        GameService 契约与适配器校验
│  ├─ adventure-http-service.js Python API v1/v2 的 HTTP 适配器（紧凑长轮询、世界约束头、会话路径回退）
│  ├─ adventure-format.js    地图和状态文本格式
│  ├─ adventure-tools.js     五个 adventure_* 工具
│  ├─ adventure-events.js    5×5 快照、变化检测、类型拆分和紧凑事件文本
│  ├─ adventure-watcher.js   紧凑观察长轮询、基线与重试
│  ├─ adventure-policy.js    事件等级、规则、动作决策
│  ├─ adventure-policy-store.js 事件策略的本地持久化
│  ├─ adventure-actions.js   插件侧固定动作（跟随）
│  ├─ adventure-event-dispatcher.js 策略执行与唤醒选择
│  ├─ adventure-prompt.js    控制器系统提示词（含世界绑定/切换规则）
│  └─ adventure-binding-store.js 绑定 `{agentId, worldId}` 的本地状态文件
├─ locale/{en,zh}.json       插件管理器标题与描述
├─ icon.svg                  原创插件图标
├─ cordis.patch.yml          bundle 插入配置
├─ data/                     运行时绑定与事件策略（已加入 .gitignore）
├─ README.md                 安装、工具、事件、协议、行为与限制说明
└─ tests/                    Node 动作、策略、调度、事件、watcher、提示词、工具层、绑定与 HTTP 测试
scripts/
├─ run-adventure.ps1         打开世界管理界面
├─ test-adventure.ps1        运行 adventure 的 Python 测试
├─ test-adventure-plugin.ps1 运行同伴插件的 Node 测试
├─ adventure-screenshot.py   生成文档截图（离屏，使用独立 demo 存档）
├─ adventure-packaging-assets.py 生成 Windows 图标与 MSIX 磁贴资源
└─ build-adventure-exe.ps1   构建单文件 exe，可选择准备 MSIX 布局
packaging/                   PyInstaller spec、Windows 资源和 MSIX 清单
saves/                       源码运行的存档、世界目录、服务端会话和日志（已加入 .gitignore）
```

`world.py`、`world_store.py`、`api.py`、`server.py`、`client.py` 的协议部分和 `processes.py` 都不依赖 Qt，可以在没有图形环境的进程里使用；只有 `ui.py` 和 `launcher.py` 导入 PySide6。进程分离后的数据流是：

```text
管理界面 ── 启动/停止 ──► LocalGameSession
                              ├── 服务端进程：World + GameApiServer ── HTTP ──► AI 插件
                              └── 客户端进程：RemoteWorld + PySide6 窗口 ── HTTP ──┘
```

管理界面只读取世界摘要，不加载正在运行的世界；客户端不直接写存档；服务端是唯一写入者。DSH 插件通过 HTTP 适配器连接到同一个运行中的服务端。工具层（`adventure-tools.js`）只依赖 `game-service.js` 中定义的接口，不直接读取 `world.py` 或特定服务端代码；事件监听层（`adventure-events.js`、`adventure-watcher.js`）消费同一份状态/紧凑观察，策略与固定动作由 `adventure-policy.js`、`adventure-event-dispatcher.js` 和 `adventure-actions.js` 组合处理。

核心按 `管理者 / 被管理者` 组织：`World` 组合 `ChunkManager` 和 `ActorManager`；被管理者实现 `ManagedObject` 接口，并通过 `Actor → Human/Companion` 复用角色状态。`world.py` 只负责锁、版本号、存档和对外快照，区块与角色规则分别留在各自的管理器里。进程层的管理者是 `WorldCatalog`（组织存档）和 `LocalGameSession`（组织进程），客户端则是 `RemoteWorld` 对服务端世界的一个远端代理。完整说明和扩展约定见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 当前不做/已知限制

- 目前没有游戏内呼叫按钮。自动唤醒只来自通过策略的事件；策略可以让插件执行固定发言或跟随，但没有独立于事件的自动巡逻任务。
- API v2 事件监听依赖存活的绑定智能体会话，并通过 `/api/observe` 长轮询等待变化；新版游戏可用时不再固定每 350ms 重读完整状态。旧版 API v1 仍会退回定时轮询。绑定是 `agentId + worldId`；多个智能体会话中，最后一次成功 `adventure_join` 的会话成为控制者，且只对当时的 `worldId` 生效。旧插件生成的只有 `agentId` 的绑定文件会被忽略，需要重新 join。
- 没有通用寻路；AI 根据 `adventure_get_state` 返回的位置和方向决定下一步，`adventure_move` 可以一次尝试多格但不会绕路。策略里的固定 `follow` 动作由插件按方向追赶人类，并在遇到阻挡或达到步数预算时停止。
- 只有一个 AI 同伴；不支持多个 AI 或多个人类联机。管理界面一次只运行一个世界；它通过同一个 `saves/session.json` 发现并拒绝重复启动。手动同时运行多个服务端仍会争用该文件，插件只会看到最后写入的那个。
- 服务端和客户端都只绑定本机回环地址，客户端也只通过会话文件连接本机服务端；当前不支持局域网/远程连接。主机上的 `/api/shutdown` 和 AI 插件共用同一会话 token。
- 单文件 exe 的 MSIX 清单已经提供，但签名/打包仍需发布者用 MSIX Packaging Tool 或 MakeAppx 完成；清单里的 `Identity/@Publisher` 必须与签名证书匹配。源码开发和冻结构建使用不同的默认数据目录。
- 单文件 exe 首次启动需要把运行时解压到 `%TEMP%`；受限启动器如果把 `%TEMP%` 设成不可写的目录，PyInstaller 可能报 “Could not create temporary directory”。把 `TEMP`/`TMP` 指向可写目录即可。
- 管理界面启动的客户端负责在退出时请求服务端关闭，所以关闭游戏窗口就等于离开这个单人世界。单独启动的服务端可以常驻，适合给插件或后续联机版本使用。
- 客户端使用同步 HTTP 请求；服务端卡顿或断开时，窗口可能会等一次请求超时后才显示连接失败。后续可以改成后台线程/异步请求。
- 管理界面现在支持多世界列表和目录式存档，但还不支持重命名、复制/导入世界或排序方式设置；同名世界是允许的。旧的 `saves/adventure.json` 仍按单文件显示，不会被自动搬进 `saves/worlds`。
- 只有 `empty` 一种地形；没有水、墙、障碍碰撞、兴趣点或实体。地图里的 `#` 和 `walkable` 掩码是给以后加入真实障碍预留的。
- 人类的窗口只支持方向键四向移动；AI 工具支持八向偏移。鼠标、触控和手柄尚未支持。
- 自动保存是每步整文件重写；探索很大的世界后会变慢，后续可改成增量区块文件或 SQLite。管理界面每次刷新会读取列表里每个世界文件来生成摘要。
- 存档支持当前 `format 4` 以及 `format 1/2/3` 的读取迁移；旧格式下次保存时升级。旧格式的 `worldId` 由路径、种子和创建时间派生，因此移动旧存档文件会改变它，直到该世界以 format 4 保存一次。生成器/未来格式不保证兼容。
- 种子纹理是验证用的占位生成器，不代表最终美术/地形设计。
- AI 的对话气泡约 8 秒后消失且不保存；名字、位置和步数会保存。
