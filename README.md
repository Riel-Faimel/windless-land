# Windless Land · 无风之地

Windless Land 是一个本地运行的 AI 共同生活冒险原型：多个真人与多个 AI 智能体在同一个无限世界中各自控制角色，人类客户端和 AI 工具使用同一套角色命令接口。地形从单一根熵派生的板块场出发，经过高程、气候和 D8 汇流逐层生成；客户端是 PySide6 桌面程序，AI 通过 DeepSeek Harness（DSH）插件接入。

![世界管理界面](docs/screenshots/adventure-world-list.png)

![无风之地的冒险世界](docs/screenshots/adventure-worldgen-ai.png)

## 当前内容

- **通用角色、账号与控制器**：每个角色有稳定的 `actorId`、名称、位置和步数；人类与 AI 通过账号登录（昵称+密码、join code、resumeToken）或本地 controller token 取得控制权，执行相同的 `move` / `say` / `interact` / `inventory` / `inventory_move` / `use_item` / `rest` 命令。账号角色有 30 秒心跳宽限，退出/掉线隐藏、恢复保留位置和物品。所有角色都有服务端权威、可持久化的左右手各 3 格快捷栏和 27 格背包；物品有 `flower_cluster`（花簇）、`raspberry`（树莓）和 `twig`（枯枝）。世界可以同时有多个真人和多个 AI。
- **生存状态**：角色有 5 项可见数值：水分、饱食、体温（°C）、精力、精神；另有隐藏健康、长期营养储备和睡眠债，不对外显示。`energy` 是短期疲劳/精力，不是卡路里，也没有注意力惩罚。饥饿拆成短期饱食和数周尺度的隐藏储备。低温按 35–32 / 32–28 / <28°C 分级并有方向性散热/取暖；口渴更早出现，发热会额外失水。病况显示名为“流感”（潜伏 1–4 日、急性期 3–7 日，咳嗽/乏力可残留到约两周），没有伤口/中毒或人际传播。**Ctrl+R** 睡眠可在任何地方开始；每次至少持续 4 游戏小时（4 现实分钟），未满时不能醒来或移动，之后按 Ctrl+R 醒来；质量由篝火、干湿与寒冷决定，睡眠按质量以最高 30 精力/游戏小时恢复，不受隐藏健康拖慢；离线/隐藏仍完全暂停。
- **terrain-v2**：唯一根熵属于板块场；从它派生板块属性、高程与坡度；年平均太阳能量 → 温度（含海拔与海陆热力）→ 温度梯度风 → 海面水汽输送与地形抬升 → 陆地湿度；最后由湿度、能量、温度与 D8 汇流逐格选择地形。地形有九种：草地、河流、湿地、小溪、江、海洋、苔原、雪地、河滩；每个模块只接受自己的生境范围，越界样本不参与抽取。**本轮不做气候反馈环。**
- **独立结构后置层**：地形确定后，独立的 `adventure/structures/` 才运行；它不并入地形模块或 `TerrainRegistry`，不改地形生成，只读取已生成区块和字段样本。协议由 `StructureSpec` / `StructureModule` / `StructureRegistry` / `StructureManager` 组成；第一个模块 `ruined_foundation`（荒原残垣）用残墙、石柱、石基和碎石等结构方块拼成小块柱廊遗迹，稀疏、确定性地生成，阻挡/可走由方块规格声明。结构生成后会把覆盖格上的花草地清为普通草地并取消对应花簇再生；UI 与地图绘制这些方块，AI 的 state 文本给出结构方块摘要；第一版严格按 16×16 区块生成，不含跨区块结构。
- **世界实体与生物**：由世界种子确定性生成树、树莓丛、兔子、鸟和狐狸。树的出现不再用固定概率：环境适宜度（能量、温度、湿度）× 低频森林覆盖度，寒带只出现针叶树冠、温带用阔叶树冠，雪地不长树；树莓丛和开花草地可采集，默认 60 秒后再生。生物在服务端共享的世界 tick 上按区域生态进行觅食、捕食、繁殖、死亡、鸟群与离线粗推进（见 [`adventure/ecology/README.md`](adventure/ecology/README.md)）。
- **多 AI 插件**：`adventure-plugin/` 通过 `adventure_login` 登录账号（首次注册需管理界面显示的 join code），提供 `adventure_login`、`adventure_logout`、角色操作、物品栏、`adventure_use_item`、`adventure_rest`、`adventure_sleep` 和 `adventure_events` 等工具。插件只保存服务器签发的 `resumeToken`（不保存密码）；新的 DSH 对话会自动恢复同一账号的同一角色并接管 controller，心跳让角色保持在线，停止心跳约 30 秒后角色隐藏但状态保留。只有顶层对话可以使用账号，委派子智能体不会接管。所有 watcher 语义事件在注意力筛选前写入按绑定持久化的日志（默认保留最近 500 条）；`attentionRules` 首条匹配决定低等级运行声明式 script 或高等级/`[special]` 通知，旧 per-type 规则保留为回退。`actor_said` 从 `state.chat` 的新公共消息按 message id 独立检测（自己的发言不触发，聊天听众可超出 5×5 移动半径）；默认的 v4 策略让附近人类发言以 L2 通知、其他 AI 发言只低等级记录，`adventure_get_state` 显示最近聊天上下文，可用 `adventure_say` 简短回复。AI 状态文本显示五项可见数值、症状、病况、睡眠状态/质量，但永远不包含隐藏健康、营养储备或睡眠债。服务端使用 API v6 的紧凑观察和长轮询。
- **客户端体验**：地形样式、四套变体、涉水动画（湿地和小溪只放慢客户端动画，不改变服务端移动）、实体/生物绘制和多角色显示。底部改为左右手各 3 格：`1`/`2`/`3` 选右手格，`Ctrl+1`/`Ctrl+2`/`Ctrl+3` 选左手格；`F`/`Ctrl+F` 使用对应手的物品，`E` 采集/拾枯枝/喝河水，`R` 在火边休息，`Ctrl+R` 睡眠/醒来，`H` 开关左上角身体详情。睡眠时 HUD 显示睡眠质量、已睡进度和是否可以醒来（至少 4 游戏小时）。Tab/I 打开 27 格背包；Top bar 的“地图 M”“区块边界”按钮已移除，但 M/C 快捷键仍有效。网络请求在后台线程执行，移动最多有 3 步本地预测并由服务端纠正，采集和整理物品也走异步通用命令通路；视野按低频率合并同步，不会因慢区块生成阻塞界面或逐键发请求。
- **经度昼夜**：本地太阳时和昼夜由世界时刻、角色所在经度（世界 x）以及纬度/季节倾角共同推导，不设全局 `is_day`，不写入存档；向东每 1024 格（一个宏观区域列）相差 1 太阳时，24576 格绕行一周，一昼夜为 24 现实分钟。太阳高度采用纬度、赤纬和时角的几何公式，黄赤交角 23.44°，因此不同纬度有不同昼长和日出日落，存在极昼/极夜及南北方相反的季节；季节年按游戏日比例缩放为 365.2422 天。顶栏显示本地太阳时，主画布和地图按可见列叠加冷蓝灰夜色；只做光照叠加，不改现有地形/美术风格。AI 的 state 文本也会显示本地太阳时和光照强度。
- **图片资产**：静态地形与结构方块已经从代码绘制迁到可替换的透明 PNG 文件（`adventure/assets/`），运行时一次性加载/缩放并缓存，wheel 和 PyInstaller 已包含；当前 49 张是沿用旧程序化绘制的 128×128 代码生成图。外部 Kenney 像素素材试过后因分辨率偏低、与角色画风不一致已弃用，后续沿这套代码生成外观继续迭代。
- **存档**：format 8 的二进制 **`world.msgpack`**（MessagePack；`pack_wire`/`unpack_wire`）保存当前所有必需顶层键，含账号、聊天、实体、结构后层（`structures`）、ecology、左右手/背包物品、身体状态、篝火、枯枝冷却、休息状态和花丛再生。不再支持旧 format 7 及更早；不写迁移。`docs/terrain-taxonomy.md` 和 `docs/character-rig.md` 记录了已确认、留待后续的地形分层与角色骨骼/换皮方向。
- **Windows 打包**：PyInstaller onedir `dist\YamAdventure.exe` + `dist\_internal\`（管理界面、服务端、客户端三种模式）以及 MSIX 布局；启动时两者必须保持相邻。

## 运行

```powershell
# 世界管理界面
python -m adventure

# 也可以单独运行服务端和客户端
python -m adventure.server --save saves\worlds\<目录>\world.msgpack
python -m adventure.client --name Alice
```

世界列表里选择或新建世界后点击“启动世界”；“添加玩家”会打开另一个本机人类客户端。AI 通过 `adventure-plugin/` 加入当前运行的世界。

## 测试与构建

```powershell
.\scripts\test-adventure.ps1          # Python：中央测试 + 地形测试
powershell -ExecutionPolicy Bypass -File .\scripts\test-adventure-plugin.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\build-adventure-exe.ps1 -Msix
```

测试使用 `QT_QPA_PLATFORM=offscreen`，并通过真实的 `RemoteWorld → HTTP → World` 路径运行 UI 测试。冻结版本的打包数据和进程行为都有独立的启动流程与 API 冒烟验证。

开发时优先只跑相关模块。`scripts/run_adventure_tests.py` 为每个测试模块启动独立子进程并行运行（默认 `min(8, CPU)` 个 worker，`QT_QPA_PLATFORM=offscreen`、UTF-8），逐模块汇总耗时；失败时把完整输出写到 `.cache/test-runner/<run-id>/<module>.log`。任一模块失败或超时会返回非零退出码。

```powershell
python scripts/run_adventure_tests.py adventure.tests.test_api adventure.tests.test_chat
python scripts/run_adventure_tests.py --pattern "*ecology*"
python scripts/run_adventure_tests.py --serial --timeout 900
.\scripts\test-adventure.ps1 -Modules adventure.tests.test_api,adventure.tests.test_chat
.\scripts\test-adventure.ps1 -Pattern "*chat*"
.\scripts\test-adventure.ps1 -Serial
```

## 目录

```text
adventure/                 游戏世界、角色/控制者、服务端、客户端和 PySide6 UI
├─ terrain/                terrain-v2：root / fields / modules / selection / core / display / tools / tests
adventure-plugin/          Windless Land 的 DSH 多智能体角色插件
packaging/                 PyInstaller、MSIX、图标和应用清单
scripts/                   冒险游戏的测试、构建和截图脚本
docs/                      文档资源与截图
server/                    归档的五子棋 Go 服务端（不再作为主线开发）
plugin/                    归档的五子棋 DSH 插件（不再作为主线开发）
tests/                     归档的五子棋插件测试
GOMOKU.md                  归档的五子棋说明
```

## 文档

- [冒险游戏说明](adventure/README.md)
- [代码组织与进程边界](adventure/ARCHITECTURE.md)
- [terrain-v2 技术指南](adventure/terrain/README.md)
- [地形水文的文献依据与取舍](adventure/terrain/LITERATURE.md)
- [生态与地形的 C++ 原生加速](adventure/ecology/NATIVE_ACCELERATION.md)
- [DSH 角色控制插件](adventure-plugin/README.md)
- [打包与 MSIX](packaging/README.md)
- [MSIX 说明](packaging/msix/README.md)

## 归档：五子棋

五子棋项目已于 2026-12-21 归档，不再作为主线开发。源码原位保留在 `server/`、`plugin/` 和 `tests/`，历史版本见 git 标签 `gomoku-v1.0.0`；完整使用说明、API 和测试记录保留在 [GOMOKU.md](GOMOKU.md)。当前主线是 Windless Land。
