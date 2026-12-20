# 冒险游戏原型 · 空地世界与 AI 同伴

这是冒险游戏的原型：程序化生成“空地”世界，按需生成区块并保存；现在还可以让一个 AI 同伴加入世界，和人类一起移动。客户端不是网页，而是一个 **Python + PySide6 桌面窗口**，俯视 2D 图形化网格，人类用方向键逐格移动。

AI 通过配套的 DSH Host 插件 `@local/yam-adventure`（[`adventure-plugin/`](../adventure-plugin/README.md)）调用游戏进程里的本地 API，加入、观察、移动和说话。加入后，同伴周围两格内的变化会作为自动事件唤醒绑定的 AI。

![AI 同伴和对话气泡](../docs/screenshots/adventure-worldgen-ai.png)

金色小精灵是加入后的 AI 同伴，气泡显示它说的话；蓝色旅人是人类。无 AI 的干净视图：[adventure-worldgen.png](../docs/screenshots/adventure-worldgen.png)；区块边界调试视图：[adventure-worldgen-chunks.png](../docs/screenshots/adventure-worldgen-chunks.png)。

## 当前完成的内容

- **种子世界**：种子是一个字符串（例如 `tongtu`），先稳定哈希为 64 位整数；同一粒种子、同一区块坐标永远生成同样的区块。
- **Minecraft 式按需生成**：区块大小 `16 × 16`，只生成视口覆盖到的区块；不预生成全世界，也不在启动时一次性算完整张地图。
- **算出来的区块马上存盘**：每个新区块立即写入 JSON 存档；人类和 AI 的位置、步数也在移动后自动保存。重新打开时，存档里的区块原样恢复，缺失的区块再用种子生成。
- **目前只有“空地”一种地形**：所有格子都可走。
- **可肉眼验证的种子纹理**：为了让空地图上能看出滚动和种子差异，每个空地格子有一个 `0..3` 的地表纹理编号，由种子和世界坐标决定；它只影响显示，不改变“空地”这个地形类型。纹理编号和地形一起存档。
- **图形化 2D 视图**：程序化草地瓦片（不同草色、草叶、小花、碎石）、带提灯的蓝色旅人角色、暖光与暗角。
- **AI 同伴**：加入后显示为金色小精灵，带名字标签；说话时出现深色圆角气泡和名字标题；离开视口时在地图边缘显示名字指示条。人类和 AI 不能站在同一格；被同伴挡住时底部会短暂提示。
- **AI 工具与控制器提示词**：五个 `adventure_*` 工具让 AI 读取双方位置/局部地图、移动、说话和管理事件策略。AI 通过 `adventure_join` 成为控制者后，插件会只给这个智能体注入一段系统提示词（工具用法、坐标、事件等级、固定动作和当前策略）；它不会清空该会话已有历史，若要彻底分离角色控制，建议用一个新的 DSH 会话加入。
- **附近变化事件与策略**：插件用紧凑观察检查同伴周围 5×5，把变化拆成 `human_entered`、`human_left`、`human_moved`、`terrain_changed`，并按 AI 可修改的规则处理。默认 `wakeAt=2`：进入/离开/地形变化唤醒，范围内走动静默；规则也可以改为总是唤醒、忽略，或执行固定的 `say`/`follow` 动作。固定处理在插件内执行，不占用模型回合；通知只带摘要和双方位置，不附完整地图。AI 自己的移动、完全在范围外的人类移动，以及说话/改名不会触发。
- **本地会话 API v2**：游戏窗口启动时在 `127.0.0.1` 上绑定随机端口，并把端口与本次启动随机生成的会话 token 写入 `saves/session.json`；窗口正常退出时删除该文件。新增 `GET /api/observe`：只返回双方位置和 5×5 区域，并支持按 `revision` 长轮询；原有 `/api/state`、`/api/join`、`/api/move`、`/api/say` 仍供工具使用。插件兼容旧 API v1 的轮询回退。插件只走本机回环，不开放局域网。
- **现代 HUD**：顶部显示种子、位置、当前区块和已生成数量；`区块边界`、`新世界`、`?` 三个按钮；底部显示操作提示和存档路径。
- **方向键移动**：上下左右逐格移动；人类保持在视口中心，世界向反方向滚动。视口随窗口大小变化；AI 通过工具移动后，窗口用定时轮询（约 120ms）更新同伴位置和对话气泡。
- **走路动画**：人类和 AI 的显示位置用平滑缓动移到新格子（单格约 0.16 秒；AI 一次跨多格时按距离延长，最多约 0.55 秒）；人类走动时世界平滑滚动，旅人有步伐起伏、脚部交替和提灯摆动，金色小精灵会随移动轻轻浮动。动画只改变画面，碰撞、存档和工具结果在移动时立即生效；角色停下后重绘计时器自动停止。
- **调试/控制**：
  - `C` 或顶栏 `区块边界`：显示/隐藏区块边界和区块坐标；
  - `Ctrl+N` 或顶栏 `新世界`：输入新种子创建新世界（覆盖当前存档）；
  - `F1` 或 `?`：操作说明；
  - `Ctrl+Q`：退出。
- **自动存档**：默认写入仓库根目录的 `saves/adventure.json`；支持 `--save` 指定别的路径。AI 同伴的位置和步数也在存档里，说话气泡不保存。Windows 上替换存档时如果目标被短暂占用，会自动重试几次；如果仍失败，完整的新存档内容会保留在同目录的 `adventure.json.tmp`，不会静默删掉。
- **存档格式 version 2**：新增可选的 `companion` 字段；`format 1` 存档仍可读取，读取后下次保存会升级为 `format 2`。生成器版本不匹配仍直接报错，不保证未来版本兼容。

## 运行

在仓库根目录执行：

```powershell
python -m adventure
```

其他方式：

```powershell
# 指定种子；存档不存在时直接创建
python -m adventure --seed my-seed

# 忽略已有存档，用新种子覆盖
python -m adventure --new --seed my-seed

# 使用其他存档路径
python -m adventure --save saves/other.json

# PowerShell 包装脚本
.\scripts\run-adventure.ps1 --seed my-seed
```

规则：

- 没有 `--new` 且存档已存在时，直接继续读档；这时再给 `--seed` 会报错，避免误以为换了种子其实没有。
- `--new` 会覆盖当前存档。
- GUI 里的顶栏 `新世界` 按钮（或 `Ctrl+N`）也可以输入种子并覆盖当前存档。

依赖：Python 3.13 + 本机已安装的 PySide6（Qt 6.9.1）。核心生成模块、API 和存档只使用标准库。DSH 同伴插件运行在 DSH 进程中，只使用 Node 内置模块。

### 让 AI 加入

1. 先启动游戏窗口（上面的命令）。
2. 在本 DSH 会话里让 AI 加入，例如说“加入游戏”或“来我旁边”。
3. AI 调用 `adventure_join`；如果没有同伴，它会在人类旁边的空格出现；之后可以调用 `adventure_get_state`、`adventure_move`、`adventure_say`、`adventure_event_policy`。成功加入后，该智能体会被绑定为控制者和事件接收者，插件会只给它注入角色操作提示词。事件默认按策略过滤：进入/离开和地形变化唤醒，范围内走动默认不打断；AI 可以修改策略。
4. 关闭游戏窗口时，`saves/session.json` 会被移除；重新打开游戏后可以再次让 AI 加入，同伴位置会从存档恢复。

插件源码和安装目录在 [`adventure-plugin/`](../adventure-plugin/README.md)，包名 `@local/yam-adventure`。如果换到新的 DSH profile，需要把该本地目录作为 bundle 安装并启用；游戏本身不会自动安装或启动插件。

## AI 同伴与工具

| 工具 | 作用 |
|---|---|
| `adventure_join` | 以 AI 同伴身份加入当前游戏，并绑定当前智能体作为附近事件接收者；如果还没有同伴，就生成在人类旁边的空格，新同伴默认叫 `DeepSeek`。已有同伴则复用并保留名字；显式传不同的 `name` 才会改名。 |
| `adventure_get_state` | 读取双方位置、方向/距离和局部地图。地图标记 `A` 是 AI 同伴，`H` 是人类，`.` 是可走地面，`#` 是不可走地面。 |
| `adventure_move` | 移动同伴。`dx` 为东西方向（`-1` 西、`+1` 东），`dy` 为南北方向（`-1` 北、`+1` 南），`steps` 为重复步数（1–30，默认 1）。遇到地形阻挡或人类所在格会提前停下。 |
| `adventure_say` | 让同伴在游戏窗口里说话，人类会看到一个约 8 秒的对话气泡。最多 160 个字符。 |
| `adventure_event_policy` | 读取或修改事件规则：等级、唤醒阈值、固定 `say`/`follow`/`ignore` 动作和冷却时间；要求调用者是当前控制者。 |

- AI 可以通过工具读取人类相对自己的方向（例如 `1 tile west`）；AI 自己移动需要调用工具，策略里的固定 `follow` 动作则由插件执行移动。
- AI 的普通回复只出现在 DSH 对话里；只有调用 `adventure_say` 或策略里的固定 `say` 动作才会在游戏窗口中显示气泡。
- 人类方向键只能上下左右；AI 的 `dx`/`dy` 可以组合为斜向移动。
- 当前每个世界只有一个 AI 同伴；人类和同伴不能进入对方所在格。移动撞到对方时停下并返回原因。
- `adventure_get_state` 会为局部视图补齐缺失区块，因此可能按需生成并写入存档；它不会移动角色，但并非严格只读。

### 附近变化事件

- 范围是切比雪夫距离 ≤ 2，即 AI 同伴中心的 5×5 格；变化被拆成 `human_entered`、`human_left`、`human_moved`、`terrain_changed` 四种类型。当前实际会触发的人类事件是走动，地形类型留给以后加入可变地形。
- 每次成功 `adventure_join` 都会把调用它的智能体会话绑定为控制者和事件接收者；之后新的 join 会接管。策略保存在 `adventure-plugin/data/event-policy.json`，由 `adventure_event_policy` 读取/修改。
- 默认规则：`wakeAt=2`；进入（2）、离开（3）、地形变化（2）唤醒，范围内移动（1）静默。AI 可以给事件类型设置等级、`notify`/`ignore`/`say`/`follow` 固定动作以及冷却时间。固定动作由插件执行，不唤醒模型。
- 只有策略决定唤醒的事件才会通过 DSH 智能体 followup 发一条紧凑消息；消息包含事件类型、等级、位置变化和双方位置，不附完整地图。AI 忙碌时排到下一回合，空闲时可被唤醒。
- 不触发：AI 自己的移动、人类完全在范围外移动、说话/改名。AI 调用 `adventure_join`、`adventure_get_state`、`adventure_move` 后，返回的状态会刷新监听基线，并清理尚未投递的旧事件。
- 系统提示词只输出给当前绑定控制者，包含操作说明、事件类型/等级、固定动作和当前策略；它不会清空该会话已有的对话历史。若要把角色控制和开发对话完全分开，可在新的 DSH 会话中让 AI 加入。

本地 API 有五个路由：`GET /api/state`、`GET /api/observe`、`POST /api/join`、`POST /api/move`、`POST /api/say`。请求必须携带 `Authorization: Bearer <session token>`。`GET /api/state` 返回完整局部视图；`GET /api/observe` 返回双方位置和 5×5 紧凑区域，并支持按 `revision` 长轮询。完整说明见插件 README。

## 生成与存档说明

### 区块生成

- 世界是无限的，坐标是整数 `(x, y)`；`x` 向右增大，`y` 向下增大。
- 新世界的人类出生在 `(0, 0)`；已有存档继续使用存档中的位置。AI 第一次加入时生成在人类旁边的空格。
- 区块坐标 `(cx, cy)` 覆盖世界坐标 `x ∈ [cx·16, cx·16+15]`、`y ∈ [cy·16, cy·16+15]`。
- 生成一个区块只读取种子和该区块坐标，不依赖其它区块是否先被访问。
- 当前地形生成器 `empty-v1` 的每个格子写入一个 `0..3` 的纹理编号；`0..3` 都属于唯一地形 `empty`。以后加地形时，可以把编码改为 `地形 × 16 + 纹理`。
- 视口由窗口尺寸决定；人类在屏幕上的格子是 `(cols // 2, rows // 2)`，所以视口不一定恰好关于人类对称。AI 的状态视图固定为以 AI 为中心的 `21 × 11` 网格。

### 存档示例

```json
{
  "format": 2,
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

实际存档每块有 16 行、每行 16 个数字；这里为缩短示例只展示前两行。`companion` 可以是 `null`（还没有 AI 加入）。首次加入后，AI 的步数也会累计。AI 说话的气泡是临时的，不写入存档。存档按区块坐标排序键，使用临时文件 + `os.replace` 原子写入。

读档时：

1. 校验 `format`（当前支持 1 和 2）、`generator`、`chunkSize`、种子、玩家数据；`format 2` 会校验 `companion`；
2. 存档中的区块数据直接使用，**不会重新生成**覆盖它；
3. 只有之后访问到、而存档里不存在的区块才从种子生成并追加保存；
4. `format 1` 没有同伴字段，读取后视为还没有 AI 加入，下一次保存写成 `format 2`。

### 测试与验证

```powershell
.\scripts\test-adventure.ps1          # Python：世界、API、离屏 UI
.\scripts\test-adventure-plugin.ps1   # Node：事件、watcher、工具层、绑定和 HTTP 适配器

# 或直接运行 Python 测试
python -m unittest discover -s adventure/tests -v

# 重新生成文档截图（离屏；使用独立的 saves/adventure-demo.json）
python scripts/adventure-screenshot.py
```

当前测试：

- **Python 42 项**：
  - 生成核心与存档 19 项：同一种子/区块的确定性；不同种子纹理不同；新世界初始无区块；31×17 视口只生成相交的 4 个区块；再次计算不重复生成；负坐标和取模正确；读取存档时已保存区块优先；存档往返；`open_or_create` 默认续档、`force_new` 才覆盖；坏 JSON/格式/生成器版本/区块数据被拒绝；非法移动参数被拒绝；AI 同伴加入、移动、碰撞、重命名和保存；`format 1` 读档迁移；说话是否过期；API 快照字段；Windows 替换被短暂占用时重试；替换持续失败时保留完整 `.tmp` 新存档。
  - 管理者与接口 7 项：`ManagedObject` → `Chunk`、`Actor` → `Human`/`Companion` 的接口/继承关系；角色校验；区块管理器的懒惰生成与只读映射；`ActorManager` 的移动结果、地形探测、碰撞、加入/改名/语音；`World` 通过组合持有两个管理器。
  - 本地 API 6 项：会话文件（v2、capabilities）和 Bearer 校验；加入、移动、说话；重复加入保留名字；参数校验和未知路由；世界替换后 API 跟随新世界；停服后移除会话文件；紧凑 `/api/observe`、revision 游标、长轮询唤醒和超时。
  - 离屏 UI 10 项：方向键移动并自动保存；跨区块生成并落盘；`C` 键与按钮同步；替换世界后 HUD 更新；AI 同伴和气泡离屏渲染、轮询刷新；人类被同伴挡住时的提示；移动插值与动画结束；人类和 AI 的走路动画启动、绘制与停止。
- **Node 插件 47 项**：
  - 工具层 10 项：五个工具注册与文本输出；地图和方向渲染；未加入时的提示；`adventure_join`、`adventure_move`、`adventure_say`、`adventure_event_policy` 的参数校验和结果格式；被人类/地形阻挡时的说明；策略读写与控制器校验；join 绑定、get_state/move 刷新基线回调，以及无 live agent 时不调用回调。
  - 事件识别与格式 9 项：5×5 快照范围（完整视图和紧凑观察两种）；进入/离开/范围内移动；忽略 AI 自己移动；人类范围外移动不触发；范围外地形变化不进入事件；类型拆分；不含完整地图的紧凑事件文本。
  - 事件策略与固定动作 15 项：默认等级与阈值；策略校验；部分规则更新；固定/通知/忽略/冷却决策；`say` 与 `follow` 本地执行；固定动作抑制唤醒；跟随算法和步数预算。
  - 事件 watcher 4 项：事件不重复；自身移动不唤醒；紧凑观察长轮询游标；观察刷新和断线重试后仍能投递。
  - 绑定持久化 1 项：写入、覆盖、坏文件/缺字段处理。
  - 策略持久化 1 项：策略往返、缺省补全、坏 JSON/非法规则拒绝。
  - HTTP 适配器 5 项：读取 `saves/session.json`、带 token 请求本地 API、解析响应；API v2 紧凑长轮询与 v1 回退；缺失/损坏/错误应用/错误版本会话文件；API 错误保留状态码与服务端消息；游戏关闭后的连接错误。
  - 控制器提示词 2 项：工具/事件/等级说明与自包含事件约束；当前策略和固定动作摘要。

UI 测试强制使用 `QT_QPA_PLATFORM=offscreen`，不会弹出窗口。Node 测试使用 Node 内置测试运行器和一个进程内 mock HTTP 服务，不需要真实游戏在运行。插件重载后，仅绑定控制者可见的系统提示词和 `adventure_event_policy` 工具已在当前 DSH 会话中验证；当前运行中的游戏窗口确认写入 `apiVersion: 2`，紧凑观察长轮询可用。固定 `say`/`follow` 动作和事件策略由 Node 测试覆盖。

## 代码结构

```text
adventure/
├─ managed.py                被管理者接口 ManagedObject（kind / to_dict）
├─ terrain.py                地形编码、Chunk（ManagedObject）、ChunkManager
├─ actors.py                 Actor（ManagedObject）→ Human / Companion；ActorManager、TerrainProbe
├─ errors.py                 核心异常类型
├─ seeds.py                  种子规范化与哈希
├─ validation.py             共享整数校验
├─ world.py                  World 顶层管理者、存档、API 快照、兼容性 re-export
├─ api.py                    仅本机回环的 HTTP API、会话 token 文件
├─ ui.py                     PySide6 主窗口、图形化瓦片/角色/AI 同伴/气泡、HUD、键盘与轮询
├─ __main__.py               CLI：--save / --seed / --new
├─ tests/
│  ├─ test_world.py          生成、存档、AI 同伴测试
│  ├─ test_managers.py       接口/继承树、ActorManager、ChunkManager、World 组合测试
│  ├─ test_api.py            本地 HTTP API 测试
│  └─ test_ui.py             offscreen Qt 交互与渲染测试
├─ ARCHITECTURE.md           管理者/被管理者模式与扩展说明
└─ README.md
adventure-plugin/             DSH Host 插件（@local/yam-adventure）
├─ index.js                  工具注册、智能体绑定、系统提示词、策略/事件调度和生命周期
├─ lib/
│  ├─ game-service.js        GameService 契约与适配器校验
│  ├─ adventure-http-service.js Python API v1/v2 的 HTTP 适配器（含紧凑长轮询）
│  ├─ adventure-format.js    地图和状态文本格式
│  ├─ adventure-tools.js     五个 adventure_* 工具
│  ├─ adventure-events.js    5×5 快照、变化检测、类型拆分和紧凑事件文本
│  ├─ adventure-watcher.js   紧凑观察长轮询、基线与重试
│  ├─ adventure-policy.js    事件等级、规则、动作决策
│  ├─ adventure-policy-store.js 事件策略的本地持久化
│  ├─ adventure-actions.js   插件侧固定动作（跟随）
│  ├─ adventure-event-dispatcher.js 策略执行与唤醒选择
│  ├─ adventure-prompt.js    控制器系统提示词
│  └─ adventure-binding-store.js 绑定智能体会话的本地状态文件
├─ locale/{en,zh}.json       插件管理器标题与描述
├─ icon.svg                  原创插件图标
├─ cordis.patch.yml          bundle 插入配置
├─ data/                     运行时绑定与事件策略（已加入 .gitignore）
├─ README.md                 安装、工具、事件、协议、行为与限制说明
└─ tests/                    Node 动作、策略、调度、事件、watcher、提示词、工具层、绑定与 HTTP 测试
scripts/
├─ run-adventure.ps1         启动桌面原型
├─ test-adventure.ps1        运行 adventure 的 Python 测试
├─ test-adventure-plugin.ps1 运行同伴插件的 Node 测试
└─ adventure-screenshot.py   生成文档截图（离屏，使用独立 demo 存档）
docs/screenshots/            文档截图
saves/                       运行时存档（已加入 .gitignore）
```

`world.py` 不导入 Qt，可以在没有图形环境的进程里使用；`api.py` 也只使用标准库。窗口只是世界核心的一个前端，DSH 插件通过 HTTP 适配器连接到同一个运行中的世界。工具层（`adventure-tools.js`）只依赖 `game-service.js` 中定义的接口，不直接读取 `world.py` 或特定服务端代码；事件监听层（`adventure-events.js`、`adventure-watcher.js`）消费同一份状态/紧凑观察，策略与固定动作由 `adventure-policy.js`、`adventure-event-dispatcher.js` 和 `adventure-actions.js` 组合处理。

核心按 `管理者 / 被管理者` 组织：`World` 组合 `ChunkManager` 和 `ActorManager`；被管理者实现 `ManagedObject` 接口，并通过 `Actor → Human/Companion` 复用角色状态。`world.py` 只负责锁、版本号、存档和对外快照，区块与角色规则分别留在各自的管理器里。完整说明和扩展约定见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 当前不做/已知限制

- 目前没有游戏内呼叫按钮。自动唤醒只来自通过策略的事件；策略可以让插件执行固定发言或跟随，但没有独立于事件的自动巡逻任务。
- API v2 事件监听依赖存活的绑定智能体会话，并通过 `/api/observe` 长轮询等待变化；新版游戏可用时不再固定每 350ms 重读完整状态。旧版 API v1 仍会退回定时轮询。多个智能体会话中，最后一次成功 `adventure_join` 的会话成为控制者和事件接收者。
- 没有通用寻路；AI 根据 `adventure_get_state` 返回的位置和方向决定下一步，`adventure_move` 可以一次尝试多格但不会绕路。策略里的固定 `follow` 动作由插件按方向追赶人类，并在遇到阻挡或达到步数预算时停止。
- 只有一个 AI 同伴；不支持多个 AI 或人类联机。同时启动多个游戏窗口会争用同一个 `saves/session.json`，插件只会看到最后启动的那个。
- 只有 `empty` 一种地形；没有水、墙、障碍碰撞、兴趣点或实体。地图里的 `#` 和 `walkable` 掩码是给以后加入真实障碍预留的。
- 人类的窗口只支持方向键四向移动；AI 工具支持八向偏移。鼠标、触控和手柄尚未支持。
- 自动保存是每步整文件重写；探索很大的世界后会变慢，后续可改成增量区块文件或 SQLite。
- 存档只支持当前的 `format 2` 和上一版 `format 1` 的读取迁移；生成器/未来格式不保证兼容。
- 窗口里的 `新世界` 会覆盖当前存档路径；尚未实现多存档浏览器或另存为。新世界没有同伴，需要重新让 AI 加入。
- 种子纹理是验证用的占位生成器，不代表最终美术/地形设计。
- AI 的对话气泡约 8 秒后消失且不保存；名字、位置和步数会保存。
