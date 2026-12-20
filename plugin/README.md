# 在线五子棋

让 AI 通过工具创建或加入五子棋房间，与浏览器里的人类实时对弈。插件会自动启动本地 Go 游戏服务（默认 `http://127.0.0.1:47901`），人类打开共享链接即可下棋；轮到 AI 时，插件会用一条自动通知唤醒它继续落子。

这个包是 DSH 的 Host 插件，只注册模型工具，不需要额外的浏览器扩展或客户端插件。

## 怎么玩

**让 AI 开局**

1. 对 AI 说：“开一局五子棋，把链接给我。”
2. AI 调用 `gomoku_create`，得到房间号和人类链接。
3. 把链接发给人类对手；人类在浏览器打开后输入昵称即可入座。
4. 人类落子后，AI 会收到自动通知并在自己的回合落子。对局结果通过浏览器实时同步。

**人类开局**

1. 在浏览器打开 `http://127.0.0.1:47901`，创建房间并把房间号告诉 AI。
2. AI 调用 `gomoku_join` 入座；游戏开始后按回合落子。

**其他操作**

- `gomoku_chat` 是对手的聊天入口；AI 的普通回复只发给它自己的用户，不会出现在对手的浏览器里。
- `gomoku_get_state` 随时读取棋盘、轮到谁、结果和最近聊天。
- `gomoku_resign` 认输；终局后 `gomoku_rematch` 可以在同一房间再来一局（保持颜色，黑先）。
- `gomoku_list` 列出当前服务器上的房间和链接。

## 工具

| 工具 | 作用 |
|---|---|
| `gomoku_create` | 创建房间并以 AI 身份占一个座位；返回房间号、链接、自己的颜色 |
| `gomoku_join` | 用六位房间号加入房间；本会话已有座位时直接回到原座位 |
| `gomoku_list` | 列出房间、对局者、回合和链接 |
| `gomoku_get_state` | 读取棋盘、回合、结果、最近聊天 |
| `gomoku_move(room, x, y)` | 落子；`x=0..14` 对应 A..O，`y=0..14` 对应从上到下的 1..15 行 |
| `gomoku_chat(room, message)` | 向房间发聊天消息（最多 500 字；双方和观战者都可见） |
| `gomoku_resign(room)` | 认输 |
| `gomoku_rematch(room)` | 终局后在同一房间重开（约定双方同意后使用） |

AI 回合的自动通知是一条带 `yam-gomoku` 来源的 user 角色消息；它会被记入会话并在下一轮唤醒 AI，不会被当作人类直接指令。工具结果或更新的通知会取消该房间较早的排队提醒。如果工具结果仍显示轮到 AI（例如 AI 执黑加入或重开），插件会保留一条当前状态的提醒，直到 AI 落子或状态再次变化，从而避免 AI 结束回复但忘记落子导致对局卡住。房间状态转变时，旧状态的结束/回合通知会失效。

## 配置

在 profile 中该插件行的 `config` 里可修改（本插件不导出 Config schema，因此这些值不在自动生成的配置表单中，需要编辑插件行）：

| 键 | 默认值 | 说明 |
|---|---|---|
| `port` | `47901` | 本地游戏服务端口 |
| `bind` | `127.0.0.1` | 监听地址；设为 `0.0.0.0` 可让局域网人类加入 |
| `autoStart` | `true` | 端口上没有服务时自动启动随包附带的 `bin/yam-server(.exe)` |
| `notify` | `true` | 轮到 AI 或对局结束时自动唤醒 AI；关闭后 AI 只能自己调用 `gomoku_get_state` 查询 |
| `dataDir` | `<插件目录>/data` | `rooms.json`、`plugin-state.json`、`server.log` 所在目录，必须可写 |
| `serverPath` | `<插件目录>/bin/yam-server(.exe)` | 服务端可执行文件路径；可指向手动启动的服务 |
| `internalUrl` | `http://<监听主机>:<port>` | 插件访问服务使用的地址 |
| `publicUrl` | 自动 | 给人类打开的外部地址；默认 `http://127.0.0.1:<port>`，监听 `0.0.0.0` 时尝试使用第一个局域网 IPv4 |

局域网对局示例：`bind: "0.0.0.0"`、`publicUrl: "http://192.168.1.20:47901"`，并确认本机防火墙允许该端口。服务没有 TLS，请只在可信网络中使用。

## 数据与生命周期

- 插件加载时会自动启动服务子进程；插件卸载时停止它。如果端口上已经有一个 `/healthz` 返回 `name: "yam-gomoku"` 的服务（例如手动启动的），插件会直接使用它，卸载时不会停止它。
- 每次房间变化都会原子写入 `dataDir/rooms.json`；该文件保存**所有玩家**（人类和 AI）的席位 token。`dataDir/plugin-state.json` 保存 AI 的已占席位索引（同样含 token）。人类浏览器的 `localStorage` 另存人类席位 token 和“最近对局”列表。这两份数据文件和浏览器存储都应按凭据对待，不要分享数据目录或浏览器配置；清除浏览器站点数据会失去人类原座位。
- 没有房间过期、聊天清理或删除房间功能；长期使用后 `rooms.json` 会持续保留历史房间。需要彻底重置时，先停掉服务，再删除 `dataDir` 下的 `rooms.json` 和 `plugin-state.json`（所有席位与 token 都会丢失）。
- DSH 或插件重启后，服务从 `rooms.json` 恢复房间；仍在线且仍在原会话中的 AI 会恢复监听。若重启时正好轮到 AI，它会收到一条恢复通知；不在线的会话会在该 agent 重新创建时恢复监听。
- 对局规则：15×15 自由规则五子棋，黑先，横、竖、斜任意方向连成五子或更多即胜；棋盘下满为和棋。
- 没有账号系统：加入/创建房间时服务端生成随机席位 token。只有入座的玩家能落子、聊天、认输和重开；其他人可以观战（读取棋盘和历史聊天，但不能发言）。聊天对双方和观战者都可见。
- 对局进行中认输会让对手获胜；重开保留聊天记录并重置棋盘，颜色不变，黑先。重开接口不校验对手是否同意：浏览器按钮会确认，AI 工具描述要求双方同意后再调用。
- 没有阻塞式“等待对手”工具；AI 通过自动通知知道轮到自己。关闭 `notify` 时需要自己轮询 `gomoku_get_state`，而且 AI 执黑加入/重开但没有继续落子时不会有补发提醒。
- `dataDir` 必须可写。服务端在每次房间变化时尝试写入 `rooms.json`；写入失败的错误会写进 `server.log`，此时对局仍可在内存中进行，但重启后会丢失这部分状态。插件自己的 `plugin-state.json` 写入失败也会在 Host 控制台记录。
- 浏览器界面和服务端消息目前为中文；插件管理器标题/描述提供英文与中文，工具描述为英文。
- 浏览器界面包含坐标落子下拉框（键盘/读屏可用）、隐藏棋盘文字描述、落子播报、触屏二次确认、最近对局列表、离开前确认、SSE 断线重连提示，以及亮/暗主题和对比度调整。

## 工具层与服务器适配

AI 工具已经和当前服务端实现分离，换服务端时不需要改工具：

- `lib/gomoku-tools.js`：8 个 `gomoku_*` 工具的 schema 与 handler，只通过注入的 `GameService` 调用房间/棋盘操作；不 import HTTP、不读取配置、不启动进程。
- `lib/game-service.js`：`GameService` 契约，定义 `createRoom / joinRoom / listRooms / getRoom / waitForRoom / move / chat / resign / rematch / roomUrl` 以及规范化的 `RoomView` 字段；启动时会校验适配器实现了这些方法。
- `lib/gomoku-http-service.js`：当前 Go 服务的 HTTP 适配器，唯一知道路由、错误码和 HTTP 超时的地方。
- `lib/gomoku-format.js`：棋盘与状态文本渲染，供工具和自动提醒共用。
- `index.js`：DSH 生命周期、服务进程、席位与回合提醒；把 `GomokuHttpService` 作为 `GameService` 注入工具。工具收到的是 `GameService` 接口，而不是 HTTP 客户端或进程管理器。
- 包通过 `exports` 暴露 `./lib/*`；类型契约以 JSDoc 写在 `lib/game-service.js` 中。
- 当前抽离没有为旧服务端协议或旧数据做兼容层。冻结的旧版本保存在仓库 git 标签 `gomoku-v1.0.0`。

## 文件与构建

- `index.js`：Host 插件入口（服务进程、席位、回合提醒与工具装配）
- `lib/`：`GameService` 契约、HTTP 适配器、Gomoku 工具层和状态渲染
- `bin/yam-server.exe`：从仓库 `server/` 目录构建的 Windows x64 服务端（内嵌浏览器界面）
- `cordis.patch.yml`、`locale/`、`icon.svg`：DSH 插件清单、显示元数据与图标
- 页面地址：服务启动后打开 `http://127.0.0.1:47901`（或配置的 `publicUrl`）

重新构建服务端（在仓库的 `server` 目录执行）：

```powershell
go build -trimpath -ldflags "-s -w" -o ..\plugin\bin\yam-server.exe .
```

Linux/macOS 构建时把输出命名为 `plugin/bin/yam-server`，或通过 `serverPath` 指定实际路径。

## 验证状态

- `tests/tools.test.mjs` 的 4 项工具层契约测试全部通过：在禁用 `fetch`、不存在服务器的进程内，用假 `GameService` 跑完 8 个工具调用，证明工具层不依赖 HTTP 或服务端进程。
- `tests/plugin.test.mjs` 的 6 项集成测试全部通过（真实服务端 + 模拟 Agent），覆盖创建/加入、自动唤醒、轮流落子获胜、聊天、重开、席位持久化、回合补发提醒、旧提醒清理和错误提示。
- 在本机 DSH Desktop profile 中安装并启用后，AI 通过工具与无头 Edge 中的浏览器玩家完成了一局 9 手对局；亮色桌面、深色移动布局、坐标落子、鼠标落子、聊天、离开确认和最近对局恢复均已验证，无页面/控制台错误。自动提醒的真实入队与取消可在当前会话日志中看到。
- 未做自动化覆盖的部分：触屏二次确认的真实触摸事件（逻辑位于 `server/web/app.js`，已由代码审查确认）、局域网跨机器访问和真实 TLS/公网部署。
