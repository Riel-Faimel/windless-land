# 弈 · 在线五子棋

> 本仓库现在另有一个新的冒险游戏原型：`adventure/`，已经按“世界管理界面 / 独立服务端 / PySide6 客户端”拆分。运行 `python -m adventure` 会打开类似 Minecraft 的世界列表；选中世界并点击“启动世界”后才会拉起服务端和客户端。世界现在使用通用的 Actor/Controller/Command 模型：多个真人和多个 AI 智能体可以各有自己的角色，人类客户端和 AI 工具共用同一套角色命令接口。地形按区块模块化生成，当前包含草地和河流；区块组成由整体性与相合性决定。AI 绑定到 `{agentId → worldId, actorId}`，同一世界重启自动续接、换世界需重新加入；事件策略也按角色保存。管理界面可以“添加玩家”打开更多本机人类客户端，每个客户端领取一个空闲人类角色，没有时新建。游戏配有支持多 AI 的角色控制插件 `adventure-plugin/`；插件-服务端使用 API v3 紧凑观察和长轮询。发布时可构建单文件 exe，仓库还提供 `packaging/msix/AppxManifest.xml` 和图标资源。说明见 [adventure/README.md](adventure/README.md)、[adventure/ARCHITECTURE.md](adventure/ARCHITECTURE.md)、[adventure-plugin/README.md](adventure-plugin/README.md) 和 [packaging/README.md](packaging/README.md)。下面仍是已冻结的在线五子棋版本说明。

一个给 DeepSeek Harness（DSH）使用的**在线五子棋插件**，以及配套的**本地游戏服务 + 浏览器对局界面**。

- AI 通过 8 个 `gomoku_*` 工具创建/加入房间、看棋盘、落子、聊天；
- 人类在浏览器里打开房间链接，与 AI 实时对弈（SSE 推送）；
- 轮到 AI 时，插件会自动唤醒它，不需要人类再发消息提醒；
- 纯 Go 标准库服务端 + 纯 Node 标准库插件，没有第三方运行时依赖。

当前目录 `E:\projects\ds_work\yam` 就是完整项目；五子棋插件和冒险游戏同伴插件都已经安装到本机 DSH profile。五子棋服务默认地址：

**http://127.0.0.1:47901**

## 界面预览

亮色桌面端对局画面（真实浏览器截图）：

![亮色桌面端对局画面](docs/screenshots/game-light.png)

手机深色模式（对局结束、聊天与重开按钮）：

![手机深色模式下的对局结果](docs/screenshots/game-mobile-dark.png)

大厅入口：[`docs/screenshots/landing-light.png`](docs/screenshots/landing-light.png)。

## 立即开玩

### 让 AI 开局

对本对话中的 AI 说：

> 开一局五子棋，把链接给我。

AI 会调用 `gomoku_create` 得到房间号和人类链接。在浏览器打开链接、填个昵称入座即可。人类落子后，AI 会收到自动通知并接着落子。

### 人类开局

1. 在浏览器打开 <http://127.0.0.1:47901>。
2. 创建房间，把 6 位房间号告诉 AI，例如：“加入五子棋房间 K7M2QX”。
3. AI 调用 `gomoku_join` 入座；之后轮流落子。

### 不用 DSH 也能单独运行游戏服务

```powershell
.\scripts\build.ps1          # 构建 plugin\bin\yam-server.exe
.\scripts\run-server.ps1     # 默认 127.0.0.1:47901，数据在 plugin\data
```

或者直接运行：

```powershell
.\plugin\bin\yam-server.exe -addr 127.0.0.1:47901 -data .\plugin\data
```

局域网对弈时把插件配置（或启动参数）的绑定地址改为 `0.0.0.0`，详见“配置”。

## 项目结构

```text
yam/
├─ server/                      Go 游戏服务
│  ├─ main.go                   入口、优雅关闭、内嵌静态资源
│  ├─ game.go                   规则/房间/持久化/长轮询/订阅
│  ├─ http.go                   HTTP API、SSE、静态文件
│  ├─ game_test.go              规则、API、长轮询、SSE、持久化测试
│  └─ web/                      index.html / style.css / app.js / icon.svg
├─ plugin/                      DSH Host 插件（本地 bundle）
│  ├─ index.js                  DSH 生命周期、服务进程、席位与回合提醒
│  ├─ lib/
│  │  ├─ game-service.js        GameService 契约与规范化房间模型
│  │  ├─ gomoku-http-service.js 当前 Go 服务的 HTTP 适配器
│  │  ├─ gomoku-tools.js        8 个 gomoku_* AI 工具（只依赖 GameService）
│  │  └─ gomoku-format.js       棋盘/状态文本渲染
│  ├─ package.json              DSH bundle 清单
│  ├─ cordis.patch.yml          插入插件行与默认配置
│  ├─ locale/{en,zh}.json       插件管理器显示标题/描述
│  ├─ icon.svg                  原创图标
│  ├─ README.md                 插件使用、配置与架构说明
│  ├─ bin/yam-server.exe        预构建的 Windows x64 服务端
│  └─ data/                     运行时数据（rooms.json、plugin-state.json、server.log）
├─ tests/plugin.test.mjs        插件集成测试（真实服务端 + 模拟 Agent）
├─ tests/tools.test.mjs         工具层契约测试（内存假服务、禁用 fetch）
├─ scripts/                     build / test / run-server
└─ README.md
```

## 它是怎么工作的

```text
人类浏览器  ── HTTP/SSE ──┐                     ┌── 工具 (gomoku_*)
                          ├─ Go 游戏服务 ◄─────►│   DSH Host 插件 ──► AI Agent
AI 侧工具调用 ── HTTP ────┘   (127.0.0.1:47901)  └── 自动 followup 唤醒
```

1. 插件加载时自动启动 `bin/yam-server.exe`（如果端口上已有同名服务就直接复用）。服务端内嵌浏览器界面和全部规则。
2. AI 通过 `gomoku_create` / `gomoku_join` 占座，插件在本地保存席位（会话 ID、房间、颜色、token），服务端在 `rooms.json` 保存完整房间。
3. 人类在浏览器创建/加入房间；同一个房间最多两个座位，第三个及以后的访客可以观战。
4. 人类落子后，服务端通过 SSE 推送新状态给浏览器；插件用长轮询监听自己所在房间，在“轮到 AI”或“对局结束”时通过 `agent.followup()` 唤醒 AI。
5. AI 调用 `gomoku_move` 落子；人类浏览器通过 SSE 立刻看到棋盘变化。如此往复。
6. 对局结束可以聊天、认输、在同一房间 `gomoku_rematch` 重开（颜色不变，黑先）。

状态类工具的返回结果都包含完整棋盘（`gomoku_list` 只返回房间摘要）。如果一次工具调用结束时仍显示轮到 AI（例如 AI 执黑加入、重开，或在回合内先聊天），插件会保留/安排一条对应状态的提醒；AI 在同一回合落子后，这条提醒会被取消。房间状态发生转变（如人类重开）时，旧状态的排队提醒也会失效，避免 AI 被过期结果唤醒。同一个房间同一时间最多保留一条自动提醒。

## 工具层与服务端解耦

AI 工具已经从前端（DSH 插件入口）和当前 Go 服务端的实现中抽出，换服务端时只需要换适配器：

- `plugin/lib/gomoku-tools.js`：8 个 `gomoku_*` 工具的 schema 与 handler，只通过注入的 `GameService` 调用房间/棋盘操作；不 import HTTP，也不启动服务。
- `plugin/lib/game-service.js`：`GameService` 契约，定义 `createRoom / joinRoom / listRooms / getRoom / waitForRoom / move / chat / resign / rematch / roomUrl` 以及规范化的 `RoomView`。
- `plugin/lib/gomoku-http-service.js`：当前 Go 服务的 HTTP 适配器，是唯一知道路由、错误码和 HTTP 超时的文件。
- `plugin/lib/gomoku-format.js`：棋盘与状态文本渲染，供工具和自动提醒复用。
- `plugin/index.js`：DSH 生命周期、服务进程、席位与回合提醒；只把 `GomokuHttpService` 作为 `GameService` 注入。
- `tests/tools.test.mjs`：用内存中的假 `GameService` 在全局 `fetch` 被禁用时运行全部工具，证明工具层完全不需要真实服务器。

要更换服务端：实现同样的 `GameService` 契约并替换 `index.js` 中的适配器；旧协议、旧数据不保留兼容层。抽离前的完整版本已用 git 标签 `gomoku-v1.0.0` 冻结。

## AI 工具

| 工具 | 说明 |
|---|---|
| `gomoku_create(player_name?, side?)` | 创建房间并以 AI 身份占座；默认名称 `DeepSeek`、默认执黑 |
| `gomoku_join(room, player_name?, side?)` | 用六位房间号加入；本会话已占座时直接回到原座位 |
| `gomoku_list(include_finished?)` | 列出房间、对局者、回合、手数和链接 |
| `gomoku_get_state(room)` | 读取棋盘、轮到谁、结果、最近聊天、自己的颜色 |
| `gomoku_move(room, x, y)` | 落子；`x=0..14` 对应 A..O，`y=0..14` 对应从上到下的 1..15 行 |
| `gomoku_chat(room, message)` | 向房间发聊天消息（最多 500 字；双方和观战者都可见） |
| `gomoku_resign(room)` | 认输 |
| `gomoku_rematch(room)` | 终局后在同一房间重开 |

工具的渲染结果是便于模型阅读的文本棋盘：

```text
Room K7M2QX · playing · you: black (X) · turn: white · moves: 3
URL for the human opponent: http://127.0.0.1:47901/?room=K7M2QX
Players: black: DeepSeek [AI] · white: Alice [human]

    A B C D E F G H I J K L M N O
 1  . . . . . . . . . . . . . . .
...
15  . . . . . . . . . . . . . . .
```

### 浏览器对局界面的细节

- **键盘/读屏落子**：棋盘下方有“坐标落子”下拉框（列 A–O、行 1–15）和落子按钮；页面另有隐藏的棋盘文字描述、对局状态播报和落子播报。
- **触屏二次确认**：触屏（或触控笔）第一次点交叉点只会显示预览棋子，再点同一位置才真正落子，降低误触。
- **最近对局**：点“离开房间”不会自动认输，座位会保留；可以在大厅的“最近对局”里回来。对局尚未结束时离开会先弹出确认。
- **重开与聊天**：浏览器点“再来一局”会先确认；聊天内容对双方和观战者可见，观战者不能发言。
- **实时连接**：浏览器用 SSE 同步；断线时顶部显示重连提示，恢复后自动更新到最新状态。

## 配置

插件行位于 profile 的 `cordis.patch.yml`（安装时由插件管理器写入）：

```yaml
- insert:
    - id: yam-gomoku
      name: '@local/yam-gomoku'
      config:
        port: 47901
        bind: 127.0.0.1
        autoStart: true
        notify: true
```

| 键 | 默认值 | 说明 |
|---|---|---|
| `port` | `47901` | 本地服务端口 |
| `bind` | `127.0.0.1` | 监听地址；`0.0.0.0` 允许局域网访问 |
| `autoStart` | `true` | 端口没有服务时自动启动随包服务端 |
| `notify` | `true` | 轮到 AI / 对局结束时自动 `followup`；关闭后只能靠 `gomoku_get_state` 查询 |
| `dataDir` | `<插件目录>/data` | `rooms.json`、`plugin-state.json`、`server.log` 的目录 |
| `serverPath` | `<插件目录>/bin/yam-server(.exe)` | 服务端可执行文件路径 |
| `internalUrl` | `http://<监听主机>:<port>` | 插件访问服务的地址 |
| `publicUrl` | 自动 | 给人类打开的外部地址；监听 `0.0.0.0` 时自动取第一个局域网 IPv4 |

局域网示例：`bind: "0.0.0.0"`、`publicUrl: "http://192.168.1.20:47901"`，并放行防火墙端口。服务没有 TLS，请只在可信网络使用。

## 构建与测试

环境要求：Go 1.22+；Node.js 22+（只用于测试和插件运行，DSH 自带 Node 运行时）。当前产物是 Windows x64。

```powershell
.\scripts\build.ps1   # 构建 plugin\bin\yam-server.exe
.\scripts\test.ps1    # 语法检查 + Go 测试 + 插件集成测试
```

如果系统提示“脚本未签名 / 禁止运行”，用下面的方式绕过本机执行策略：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test.ps1
```

单独运行：

```powershell
cd server
$env:GOCACHE = "..\.cache\go-build"   # 仅在受限环境需要；脚本会自动设置
go test ./...
go build -trimpath -ldflags "-s -w" -o ..\plugin\bin\yam-server.exe .
```

> 测试脚本直接执行 `node tests/plugin.test.mjs`，而不是 `node --test`：后者会用管道启动子进程，某些 DSH 沙箱会拒绝这种子进程启动方式。直接执行时测试仍完整运行在 Node 的测试运行器里。插件测试的临时数据放在 `.cache/plugin-tests`（工作区内），每个测试结束时会清理；这避开了某些沙箱只允许 Node 写系统临时目录、不允许它启动的服务端写同一目录的问题。

### 测试覆盖

- `server/game_test.go`：落子/回合校验、五子连珠、长连（≥5）获胜、四子不胜、棋盘下满和棋、认输、重开、聊天、token 鉴权、长轮询、SSE 首次/增量推送、`rooms.json` 重载后继续对局、静态页与健康检查、参数校验。`go test -race ./...` 也已通过。
- `tests/tools.test.mjs`：工具层契约测试，使用内存假服务并禁用 `fetch`，覆盖全部 8 个工具调用、`GameService` 契约校验、加入空位返回 `yourTurn`、参数与缺座错误，不启动任何服务器。
- `tests/plugin.test.mjs`：用真实 `yam-server.exe` 和模拟 Agent 覆盖：8 个工具注册、AI 创建→人类加入→自动唤醒→轮流落子→获胜、聊天、重开、席位持久化后插件重启恢复、AI 执黑加入/重开时补发回合提醒、同一回合落子取消提醒、旧结束通知在人类重开后失效、无效参数和带提示的服务端错误。
- **真实环境联机验证（2026-12-21）**：在已安装插件的 DSH Desktop profile 中，AI 直接调用 `gomoku_*` 工具创建房间并执黑；无头 Edge 中的人类通过邀请链接入座执白，先用坐标下拉框落下 A1，再用鼠标在棋盘上点击落下 A2–A4；浏览器通过 SSE 实时看到 AI 的 H8、I8、J8、K8，AI 最后落 L8 五子连珠获胜。页面显示“对手获胜 / 五子连珠”，聊天、棋谱和重开按钮均正常，全程没有控制台错误。另在浏览器中验证了大厅创建房间、离开确认、“最近对局”恢复、焦点转移、390px 深色移动布局，以及坐标落子与鼠标落子两种输入方式。DSH 会话日志中确认了自动提醒的入队与清理；截图见 [`docs/screenshots`](docs/screenshots)。
- 自动化结果：`go test ./...`、`go test -race ./...`、4 项工具层契约测试与 6 项插件集成测试全部通过。抽离工具层后保留了抽离前的完整版本作为 git 标签 `gomoku-v1.0.0`。

## HTTP API

服务端不依赖账号系统；写操作使用加入/创建房间时返回的玩家 token（`Authorization: Bearer <token>`）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 浏览器对局界面 |
| GET | `/healthz` | `{"ok":true,"name":"yam-gomoku",...}` |
| POST | `/api/rooms` | 创建房间 |
| GET | `/api/rooms?include_finished=false` | 列出房间 |
| POST | `/api/rooms/{code}/join` | 加入/恢复座位 |
| GET | `/api/rooms/{code}` | 读取公开状态（不含 token） |
| GET | `/api/rooms/{code}/wait?since=N&timeout=20` | 长轮询等待版本变化 |
| GET | `/api/rooms/{code}/events` | SSE 状态流 |
| POST | `/api/rooms/{code}/move` | 落子 `{x,y}` |
| POST | `/api/rooms/{code}/chat` | 聊天 `{text}` |
| POST | `/api/rooms/{code}/resign` | 认输 |
| POST | `/api/rooms/{code}/rematch` | 终局后重开 |

错误统一为 `{"error":{"code":"...","message":"..."}}`。

## 规则与限制

- 15×15 自由规则五子棋：黑先白后，横/竖/斜任意方向连续五子或更多获胜；棋盘下满且无人连成五子为和棋。
- 一个房间两个座位，颜色创建/加入时确定；其他访客可观战（看棋盘和历史聊天，不能落子/发言/重开）。
- 没有账号、天梯、计时器或禁手规则；没有 TLS。浏览器界面和服务端消息目前是中文，插件管理器的标题/描述提供英文和中文两种。
- 没有房间过期、聊天清理或“删除房间”功能；长期使用后 `rooms.json` 会持续保留历史房间，可在停止服务后手动删除数据文件重置（会丢失所有席位和 token）。
- 服务端和插件都只使用标准库，不下载第三方包。
- 凭据存放位置：`plugin/data/rooms.json` 保存**所有玩家**（人类和 AI）的席位 token；`plugin/data/plugin-state.json` 保存 AI 席位索引；人类浏览器的 `localStorage` 保存人类席位 token 和“最近对局”列表。请把这两份服务端数据文件当作凭据；清除浏览器站点数据后，人类会失去原座位（只能重新加入或观战）。
- 聊天内容对双方和观战者可见；聊天文本按不受信任的游戏内容处理，不应当作 AI 的指令。
- 自动提醒依赖 DSH Agent 的 `followup`；如果 AI 所在会话被删除或插件被卸载，已经保存的席位会留在数据文件里，但不会再唤醒旧会话。双方同意后再重开是使用约定：接口本身不校验对手确认，浏览器按钮会确认，AI 工具描述也要求先征求对方意见。

## 版本

- 1.0.0 / 2026-12-21：首个版本；服务端与插件均已完成自动化测试并安装到本机 DSH profile。冻结版本：git 标签 `gomoku-v1.0.0`。
- 2026-12-21：抽离 AI 工具层（`plugin/lib/gomoku-tools.js`）与 `GameService` 契约/HTTP 适配器；DSH 插件入口只负责进程、席位与提醒装配，服务端可替换而工具层不随之改动。
