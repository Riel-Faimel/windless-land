# Windless Land 交接 TODO

> 状态：**P0–P9、C++20 native 加速、账号多人、经度/纬度/季节昼夜、独立结构层、苔原/雪地/河滩、PNG 精灵管线（代码生成图）、生存版 v1/v1.1/v1.2（地理环境/身体与流感/双手物品/UI/插件/睡眠与身体校准）均已完成并合入本地 main**。外部 Kenney 素材已按用户要求弃用并恢复代码生成外观。设计气质仍是去任务化荒原/遗迹探索，不加任务/目标循环，也不加内置 NPC；地热魔法/敌对温泉精灵、ATP/乳酸只是后续讨论方向（未实现）。
> 用户环境有 GHC，但已决定**不引入 Haskell/惰性求值**，保持纯 Python。不要擅自杀掉用户启动的游戏进程，也不要在没有明确必要时反复跑全量测试。

## 2026-12-24 生存模型 v1.1（已合入 main）

- **研究**：`survival-data-research` 子智能体核对 CDC/AASM/NASEM/ACSM 等来源；结果记录在 `docs/survival-model.md`（能量/水/睡眠/低体温/流感范围与取舍）。`energy` 仍叫“精力”，只代表短期疲劳，不是卡路里；用户确认**本轮不做注意力数值或随机失败**。`morale` 保留为游戏化士气，未来抑郁独立成病况。
- **身体**（`body-v11`）：新增隐藏 `reserve`（饱食 <20 才按 3.5/日消耗、>=70 按 4/日回补；reserve 0 才积累 starvation strain；约 4–6 游戏周倒地，取代 6.3 天）；隐藏 `sleepDebt`（清醒 +0.5/h，睡时 quality×1/h）；`Ctrl+R` 任意地点睡眠（无需火）；`sleeping/sleepQuality` 顶层快照（quality 受干燥/篝火/寒冷/雪/湿影响）；`R` 火边休息仍保留；`sleep` 与 `resting` 互斥，普通动作先唤醒；高睡眠债降低精力恢复；不显示隐藏值。
- **寒冷**：取消 34.8°C 目标；按游戏小时方向性降温（冷/雪/湿/湿地潮湿）与篝火 +0.75°C/h 回暖；低体温 35–32/32–28/<28 三级、<31 寒战停止、分级 strain/精力消耗/症状；河滩不湿身、湿地 only damp。
- **口渴/流感**：口渴 <80、口干 <60、脱水 <30；体温 >37.5°C 时发热额外失水 `8×(T−36.5)/日`；`flu` 显示名改“流感”；约 70% 有发热（其余无典型发热）；新增咽痛/鼻塞流涕/肌肉酸痛/头痛；恢复期延到发病后约 14 日；无传播/伤口/中毒。
- **UI/插件**（`ui-v11`、`plugin-v11`）：Ctrl+R 睡眠/醒来、质量好/一般/差显示、F1/底部提示更新；插件新增 `adventure_sleep`、睡眠状态/质量文本、README 更新为 API v6/双手/新工具；“感冒”更新为“流感”。`SAVE_FORMAT` 仍 8、`API_VERSION` 仍 6；旧 format 8 的 body 缺新字段按默认值加载（reserve 100/sleepDebt 0/sleeping false/febrile true）。
- **验证**：body-v11 36 + hands20 + world25 =81 OK（107s），client 1 OK；ui-v11 client29 + inventory_ui18 + targeted UI71 + full UI81 OK；plugin 165 OK；lead 合并后组合 231 tests OK（第二次重跑；第一次有一项 `StructureUiTests` 像素偶发，单测/20 次循环及重跑均通过，疑似顺序/渲染时间敏感）。编译检查已过。

## 2026-12-24 生存模型 v1.2：强制最短睡眠与精力步耗小调（已合入 main）

- **步耗**（`8410220`）：`MOVE_ENERGY_COST` 0.15 → **0.02/格**（健康系数仍 1–3x）；满健康 10 格约 0.2。用户认为每格 0.1–0.2 精力不正常。用户后续提出“1 格=1 米、步行约1.5 m/s、普通步行不堆乳酸、单步恢复<1秒”的 ATP/乳酸讨论；**只研究讨论，尚未改移动动画速度或实现 ATP/乳酸模型**。当前 UI 移动动画为 0.12+0.035s/格（约 0.155s/格，≈6.45m/s）。
- **最短睡眠**（`6f5cf46`，`sleep-core-v12`）：`SLEEP_MIN_GAME_HOURS=4.0`（4 现实分钟）；持久化 `sleepElapsed`（旧 format8 缺省0）；未满前 `sleep:false` / 物理动作被拒（`WorldError` 中文剩余时间），满后按 Ctrl+R 醒，无自动醒；`sleepElapsed`/`sleepCanWake` 顶层公开字段；`SAVE_FORMAT=8`、`API_VERSION=6` 不变；`sleep:true` 幂等不重置。
- **强睡眠恢复**：`SLEEP_ENERGY_RECOVERY_PER_HOUR=30.0`，睡眠 = `30×sleepQuality`/小时，**不乘隐藏健康系数**；满质量约 4h 回满，雪地+火 quality .7 约 4.8h；仍受水分/饱食≥30、流感期因子和睡眠债 penalty/ceiling。`R` 火边休息保留（清醒的短休息精力恢复仍按健康系数 ×2.0；与睡眠是两套）。
- **UI/插件**（`36b1515`、`ec21ca2`，`sleep-ui-v12`、`sleep-plugin-v12`）：显示“睡眠中 · 质量 · 已睡 X/4.0 游戏小时/已睡满可按 Ctrl+R 醒”；提前醒提示“还不能醒来…”且不乐观清除睡眠；help/底部提示4h；插件状态文本含 elapsed/remaining/canWake、prompt/工具说明/README 更新。合并 `c625b02`。
- **验证（少测试）**：core `test_body`41+hands20+world25，UI client29+inventory_ui18+6 targeted，plugin165；lead 合并后只检查 `git diff --check`，未再跑全量。文档更新后 commit/push 待记录。

## 2026-12-24 生存版 v1（已合入本地 main）

- **地理环境**（`geo-climate`）：`FieldSample.solar_energy` = 年平均晴天太阳能量（kWh/m²/day，由地轴倾角/太阳高度积分，按 y 缓存）；温度 → 温度梯度风 → 海面水汽输送/地形抬升 → 湿度，旧纬度 plateau 温度不再驱动 `ClimateField`。**不做反馈环**。
- **地形/树**（`terrain-habitats`、`forest-density`）：草地温度 ≥0.45（软边 0.40），越界 `membership==0`；苔原/雪地/河滩用太阳能导出的温度/湿度范围；有 156 项地形测试和覆盖测试。树改为 环境适宜度 × 低频森林覆盖度，寒带用针叶变体（1/3）、温带阔叶（0/2），雪地无树、苔原仅稀疏针叶。
- **身体与病况**（`body-flu`）：五项可见值 hydration/nutrition/bodyTemperatureC/energy/morale；隐藏 `health`（不进入任何快照/UI/插件文本）影响移动有效步数、精力消耗、恢复和 downed；`flu`（感冒）潜伏 1–4 日、症状期 3–7 日、恢复 1–3 日，无传染/伤口/中毒；离线/隐藏暂停且不补算。`SAVE_FORMAT=8`、`API_VERSION=6`。
- **双手与物品**（`hands-items`）：`right_hand` 3 + `left_hand` 3 + `backpack` 27；物品花簇/树莓/枯枝；E 依次采集、树旁拾枯枝（每树 120s 冷却）、接淡水喝水；`use_item` 吃树莓/用花簇/用 3 枯枝搭篝火；`rest` 在火边 2 格内休息；campfires/resting/twig cooldowns 持久化，篝火 480s。
- **UI/插件**（`client-ui`、`ai-plugin`）：1–3 选右手、Ctrl+1–3 选左手、F/Ctrl+F 使用对应手、E 交互、R 休息、H 开关左上身体面板；收起只显示症状行。顶栏地图/区块边界按钮移除，M/C 保留；底部双手栏、篝火绘制、状态解析。插件 API v6、`adventure_use_item`、`adventure_rest`、新容器枚举、body 文本（不含 health）；插件测试 162 通过。
- **验证/状态**：各子任务定向测试通过（geo 92、terrain 156、forest 109、body 18 + 相关 54、hands 98 中 1 个旧 tile 99 测试已由 lead 修正、client 28 + inventory_ui 15 + targeted UI 41、plugin 162；UI 全量 77 中 1 个旧 6×4 断言已由 lead 修正）。lead 在最终合并后的组合测试因沙箱临时目录写权限 + 提权被拒未跑完；等用户/更高权限复核。
- **存档决定**：format 7 不迁移（旧世界需新开）；未确认是否要补 Riel 旧世界迁移。记录文档 `docs/terrain-taxonomy.md`（下次改地形的基底/群落/聚集定义与独立模块化）和 `docs/character-rig.md`（以后做轻量 2D 骨架/换皮，本轮不做）。

## 2026-12-23 回退：外部 Kenney 素材弃用，恢复代码生成 PNG

- **反馈**：用户认为 Kenney 版“太像素风/分辨率还是太低，和人物都不是一个画风”，决定不再使用外部素材，回到之前的代码绘制外观。
- **处理**：将 `README.md`、`adventure/README.md`、`adventure/ARCHITECTURE.md`、`adventure/assets/README.md`、49 张 assets PNG、`adventure/sprites.py`、`adventure/tests/test_assets.py` 恢复到 Kenney 尝试前的 `83d38a3` 版本；删除 `adventure/assets/Kenney-License.txt` 和 `scripts/build-kenney-art.py`。恢复后的 49 张仍为 128×128 透明 PNG，来自旧程序化 painter 导出/地形模块生成，加载采样回到 `smooth`。Kenney 的提交仅留在 git 历史，不再生效；候选报告 `docs/art/asset-candidates/` 继续作为本地调研资料 untracked。
- **验证**：`test_assets` + `TilePaintingTests` + `StructureUiTests` + `SolarUiTests` + `LocalMapUiTests` = 51 tests OK；49 张资产均为 128×128，Kenney license/生成脚本已移除。后续提升美术应沿代码绘制方向做，不再直接引入这套 Kenney 低分辨率像素图。

## 2026-12-23 追加：PNG 资产、三地形、太阳纬度季节、压花修复

- **PNG 精灵管线**：`adventure/assets/` 的 49 张 128×128 RGBA PNG 是静态地形（九种样式×4 变体=36）和结构方块（wall3/pillar2/floor4/rubble4=13）的唯一来源；当前全是沿用旧外观/简单生成的代码图（Kenney 试接已按用户反馈回退）。`adventure/sprites.py` 用 `importlib.resources` 校验/加载并按格像素预缩放缓存（默认 `smooth`），`paintEvent` 不读盘、缺图不回退程序化绘制；wheel、MANIFEST、PyInstaller 都已打包。旧程序化地形/结构 painter 已从 UI 删除（约 968 行）。
- **三种新地形模块**：苔原（id 6，`tundra`，可走；低温带 + 坡地上限，base_weight 1.0），雪地（id 7，`snow`，可走；更严格的低温/雪线，base_weight 0.85），河滩（id 8，`riverbank`，可走；低洼、平坦、flow 适中且湿度高，base_weight 0.68）。都走 `TerrainSpec`/`TerrainModule`、有 4 个变体、`TerrainAppearance`、地图标签、预览符号和占位 PNG；`terrain-v2` 区块 schema 未变。河滩是场条件近似，不能保证与最终河流/溪流栅格相邻（选择器没有邻格条件）；结构仍只放 grass/wetland。
- **结构压花修复**：`World._clear_flowers_under_structures` 在每次区块填充时把结构格上的开花草地（variant 2）清为普通草地（variant 1）并移除对应 `_flower_regrowth` 计时；幂等、先于实体生成，存档/读档一致。结构不会改地形生成规则，仅清除覆盖格的花簇状态。
- **太阳纬度与季节**：`LatitudeLayout.latitude_degrees_at(y)` 以种子布局的赤道/极地边界把 y 映到 [-90,90]（地图北面为正）；`solar.py` 加 `AXIAL_TILT_DEGREES=23.44`、`SOLAR_YEAR_DAYS=365.2422`（`SOLAR_YEAR_SECONDS = 1440*365.2422`），太阳高度 = 纬度/赤纬/时角几何公式；payload 增 `latitudeDegrees/seasonAngleDegrees/declinationDegrees/dayLengthHours/sunriseLocalHour/sunsetLocalHour`（极昼/极夜日出日落为 null）。经度时差不变，所有值派生不写存档；UI 提示/地图信息显示纬度与昼长。
- **素材调研**：`docs/art/asset-candidates/REPORT.md` + `index.html` + 17 张官方预览图（untracked，调研用；不提交版权预览）。按像素/手绘/扁平/预渲染风格给 7 个主候选；推荐 A1 LPC（全包像素）、B1 CodeSpree + B3（现代厚涂）、C1 Kenney（CC0）。用户选过 C1 Kenney 试用后，认为分辨率偏低、与角色画风不一致，已回退并放弃外部素材；之后以代码生成外观为基准。
- **验证**：`test_solar`+`test_latitude` 27 tests OK；地形模块/metadata/assets 38 tests OK 后合并三地形又修种子并重跑 29 tests OK；UI Tile/Solar/Structure/LocalMap/Chat/Input 35 tests OK；结构压花 3 tests OK（调整过与新地形相关的测试种子/选址）；`test_riverbank` 更新为合并全部地形后的种子 `riverbank-merge-11`；回退后的资产/UI 定向测试 51 tests OK。当前本地 main 已同步到 origin（docs/art 调研目录保持 untracked，不提交官方预览图）。

## 独立结构后置层（2026-12-23）

- **边界**：先按原样生成地形，再运行独立 `adventure/structures/`；结构不并入 `TerrainRegistry`，不参与地形候选、权重或仲裁，只读取已生成区块和只读字段样本。结构块的协议是 `StructureSpec` + `StructureModule.generate(ctx)`，注册表 `StructureRegistry`、惰性管理器 `StructureManager`、只读 `StructureContext`、数据化方块调色板。
- **第一个模块**：`ruined_foundation`（荒原残垣），9×7 的残破柱廊/围墙，只放在 `grass`/`wetland` 的可走地块；每块区独立确定性 roll（`RUINED_FOUNDATION_CHANCE=0.06`，约 17 块一处的均值），内容只读/不改地形。方块：`wall`（3 变体，阻挡）、`pillar`（2 变体，阻挡）、`floor`（4 变体，可走）、`rubble`（4 变体，可走）。严格 chunk-local，尚无跨区块结构。
- **World**：地形之后先 pop 结构再 pop 实体；实体避让全部结构格；移动和地面生物探测同时检查阻挡结构块。`World.structures`/`structures_at`/`blocking_structure_at`；view/observe 顶层新增 `structures: [{kind,x,y,variant}]`（矩形过滤、按 y/x 排序，observation 无中心角色为空；world_snapshot 不含）。`SAVE_FORMAT=7`，必需顶层 `structures`（version 1、populatedChunks、blocks），旧 format 6 直接拒绝、不迁移。
- **客户端/UI**：`RemoteWorld.structures` 解析（缺失/畸形空列表，不破坏视图）；GameCanvas 在地形之后/景物之前按调色板绘制预渲染的 13 个石质方块变体；地图加四类结构 marker 和图例，并显示结构计数；已有 solar 夜色层仍最后叠加，原有实体/角色 marker 优先级不变。只做结构方块画面，不改现有地形/美术。
- **AI 插件**：`formatState` 在 `state.structures` 有效时追加 `Structure blocks in view: wall N, ... Nearest: ...`，缺省/畸形不输出；提示词说明墙/柱阻挡、地板/碎石可走，结构只是遗迹，不携带任务/NPC/物品语义。
- **验证**：核心 `test_structures` 20 tests OK + 受影响的 format-7/world/entity 定向测试 OK；客户端/UI 解析与渲染 24 tests OK（含 solar/map 回归），未跑全量 test_ui/test_world；插件全量 **153 tests pass**。主工作区 `main` 已合并三部分（核心 3734d97、插件 4fba696、UI 3ea752c/d508e74 + merge 2fb5448）。

## 经度昼夜初版（2026-12-23；此后已加入纬度与季节，事实以上文“追加”一节及当前文档为准）

- `adventure/solar.py` 是无状态纯函数模块：一昼夜 1440 秒（游戏尺度的 24 现实分钟），每 1024 格（1 个宏观区域列）相差 1 太阳时（15°），24576 格经度绕行一周。`phase = (epoch/day + x/period) % 1`：0 地方午夜、0.5 地方正午，向东更晚（初版所有纬度都是 6:00/18:00；后来加入纬度与赤纬后不再如此）。没有 `World.is_day`/全局 phase 字段，不写存档、不改变 SAVE_FORMAT/API_VERSION。
- `World.view_snapshot`/`observation_snapshot` 顶层 `solar` 用请求 `now`（或 ecology clock）和中心角色 x/y 派生；初版字段含 `epoch/x/longitudeDegrees/longitudePeriodCells/dayLengthSeconds/phase/localHour/localClock/sunElevation/daylight/period`；加纬度后新增 `latitudeDegrees/seasonAngleDegrees/declinationDegrees/dayLengthHours/sunriseLocalHour/sunsetLocalHour`；observation 无中心角色时为 null；world_snapshot 不带 solar。
- 桌面 UI：顶栏 `solar_label`（`太阳时 HH:MM · 昼/暮/夜`），主画布按每个可见世界 x 的本地白昼绘制 28 段冷蓝灰夜色渐变（峰值 alpha 128，白昼为 0）；地图信息显示太阳时并同样按列染色；0.5 秒专用时钟用 monotonic 推进而不依赖 revision/网络，关闭停表；缺少 solar 时无芯片/无染色。只叠加夜色，不改现有地形/美术，不做整体美术重做。
- 插件：`formatState` 在 state.solar 有效时追加 `Local solar time: HH:MM (period), daylight NN%.`；缺失/畸形忽略；`adventure_get_state` 提示/工具描述说明本地太阳时随经度变化，不是全局世界开关。事件日志/自动通知不新增内容。
- 验证：`test_solar` 10 tests OK；`test_world`/`test_client`/`test_api` 定向通过；`SolarUiTests`+`LocalMapUiTests` 15 tests OK；Input/Chat UI 9 tests OK；合并插件全量 **148 tests pass**。没有跑全量 Python/全量 test_ui。

## 账号多人已完成（2026-12-23）

- **服务端**：API v5、`SAVE_FORMAT=7` 的二进制 `world.msgpack`（含独立 post-terrain 结构后层 `structures`）；昵称+密码账号（PBKDF2-HMAC-SHA256，resumeToken 只存 hash），每账号每世界一个角色；注册需要 join code，登录/恢复不需要；`logout` 立即隐藏并撤销 controller/resumeToken，无心跳约 30 秒后隐藏但保留状态；心跳可恢复；隐藏角色不进入公开快照/聊天/阻挡/碰撞；`--host 0.0.0.0` 与 `--presence-grace-seconds`；服务端启动时生成 joinCode 并写入 session JSON。
- **桌面 UI**：管理界面“加入远程世界”对话框（地址、join code 仅注册需要、昵称、密码、登录、注册并进入、恢复上次）；运行时显示 LAN IPv4:port、joinCode 和防火墙提示；本地世界启动命令固定 `--host 0.0.0.0`；账号窗口有“退出角色”（立即 logout），普通关闭只释放 controller；本地 host-token 角色不显示退出角色。远程 UI 只保存地址/昵称/resumeToken（不保存密码）。
- **DSH 插件**：`adventure_login` / `adventure_logout`；`adventure_join` 和 host-token 创建/认领角色已删除；插件只保存 resumeToken 和必要元数据；新 DSH 对话自动恢复同一账号角色并接管 controller；旧对话不自动反抢，新对话退出后旧对话的一次显式工具调用可恢复；10 秒心跳（上限 10 秒，可随 grace 缩短）；watcher/agent dispose/插件卸载时停止心跳；只有 subagent-tree root（顶层对话）可使用/自动恢复账号，子智能体被拒绝且不会接管；同世界重启一次性自动恢复，换世界需重新登录；`INVALID_RESUME_TOKEN` 清本地凭据；已加 heartbeat 被新对话接管的竞态回归测试。
- **旧数据清理**：Python 旧存档/旧 ecology/旧角色迁移/旧地形迁移工具、插件旧策略迁移和 host 认领入口均已删除；主工作区旧 JSON 世界和 `saves/adventure.format3.bak` 已删除，旧存档不做迁移。
- **验证**：账号服务器 `test_accounts` 10 tests OK；客户端账号传输 7 + 进程测试 1 OK；launcher 远程登录/退出/网络信息 8 tests OK；账号角色 UI 3 tests OK；插件全量 **144 tests pass**（含账号/心跳/子智能体/接管竞态）；PyInstaller onedir `dist\YamAdventure.exe` 重新构建，冻结 server API v5 冒烟通过注册→logout→登录，native 已加载。

## 已完成并合入 main

| 阶段 | 内容 | 提交 |
|---|---|---|
| P0 | 生态设计文档与文献（`adventure/ecology/README.md`、`LITERATURE.md`） | `2295ac6`、`28e9b15`、`b1bc857` |
| P1 | 生态 spec / `EcologyRegistry` / `RegionKey` / `RegionRandom` / benchmark | `327e324` |
| P2 | 区域承载量、草场、活跃兴趣 TTL（60s/16 区）、存档 `ecology`、取消每区块刷生物 | `f8fa443` |
| P4/P4b | 纯区域食物网抽样、接入区域状态/存档；旧 v1 区域保留 legacy 不重抽 | `41e799e`、`0286ae2` |
| 地形 | 种子派生五带随机纬度、温度平台+连续过渡、调研文档 | `7b2925d`、`e142e84` |
| AI/玩家地图 | AI 地图 R/S/实体/生物；M 键本地地图、自动刷新、图例、rock/stump | `fbdb4ec`、`1b34988`、`1928c88`、`8ab8d16` |
| 注意力 | 持久事件日志、`attentionRules`/等级/脚本/冷却、`adventure_events`、v2→v4 迁移、`actor_said` 人类对话默认 L2 唤醒 | `c26d051`、`5284395` |
| P3 | `EntitySpec`/`EntityRegistry`；tree、raspberry_bush、rock、stump；采集/阻挡/再生数据化 | `71edba1` |
| 游戏内聊天/协议 v4 | 附近公开聊天（15×15，`CHAT_RADIUS=7`，持久 200/快照 50）；Enter 才显示的对话框（发送后保留，Esc/失焦关闭）；全部游戏 HTTP API 改 MessagePack 二进制 v4，Python/Node wire 互通 | `eb46b24`、`0427350`、`57e14c6`、`497321e`、`d0c94ab`、`8eab6ab` |
| P5 | 兔/狐个体能量、真实取食/捕食、两亲本繁殖、遗传变异、v3 存档与 v1/v2 迁移 | `2acc44b` |
| P6 | `gene_effect_floor/span`、`metabolic_scale`、兔/狐生命史校准、选择证据、小种群漂变验证 | `997273b` |
| P7 | 鸟独立 `seeds_insects` guild、真实能量/繁殖/遗传、小群 boids、飞行/停栖/取食状态机、P7 持久化与 v1–v3 迁移（`ecology.version=4`） | `4e69918` |
| P8 核心 | 非活跃 local lazy 粗推进（有界、保留基因/真实 min/max、不 target 补位）、macro 狐同 macro 迁移（冷却/守恒/真实兔 prey）、interest 持久化、`debug_summary()`、`ECOLOGY_VERSION=5` | `dd1fffd` |
| P8 UI/调试 | `GET /api/world/ecology` 只读摘要 + F3 生态调试浮层（1s 刷新、错误可恢复）；二进制客户端/worker 支持 | `23471ee` |
| 测试工具 | 并行/选择性 Python runner：`scripts/run_adventure_tests.py`；`test-adventure.ps1 -Modules/-Pattern/-Jobs/-Serial`；测试 API 共享世界模板、wire HTTP helper、插件 binary fixture（test_api 66.8→26.5s，插件运行 7.4→~5s，完整并行 36 modules 约4分27秒） | `ceb46bd` 等 |
| P9 验收 | 一次性并行全量 36 modules / 477 tests（266.60s；34 pass，2 个并行争用 flake 均已串行确认 PASS）；插件 120 tests pass；独立 benchmark；P9 报告与验收记录 | `c0b34bc`、`fd578e4` |
| 打包修复 | PyInstaller 改 **onedir**（解决 onefile “can not create temp”）；`dist\YamAdventure.exe` + `dist\_internal\`；`scripts/smoke-adventure-exe.py`；server binary API 冒烟通过；MSIX 布局已重建（未签名） | `58298a8` |
| P9 性能优化 | `Creature._fast_replace`、pool 排序/seed 缓存、每物种 link/草场/系数快路径、未生成区块 land-probe 缓存；新增 `--stress-active-agents 360`；block/densest 优化后全部 tick ≤50ms | `9653444` |
| Native C++20 | 可选 `adventure.native._native`：terrain elevation/slope、life pass1、deterministic movement、fast_replace；Python fallback；`YAM_NATIVE=0/1`；wheel + onedir exe 实测加载 native；block/densest/stress 全部 60 tick（含 cold）≤50ms（stress cold 32.2ms） | `414278c`（merge `485fc30`） |

## 最终验证/残余风险（不要再隐藏）

- **功能/协议/插件/打包冒烟通过**；完整 Python 全量为优化前 477 tests，优化后跑了定向 `test_ecology_p5-p8`（53）+ `test_ecology_p2/p4b` + movement determinism（25）均 OK。**优化后没有再跑 477 全量**。
- 性能（quiet，60 ticks×0.25s）：优化后 block（stored362/active99）cold 23.8ms, warm avg 6.6/p95 11.7/max 16.2；densest（stored360/active220）cold 47.8ms, warm 13.6/20.2/27.4；两组全部 tick ≤50ms。**360-active 合成 stress**（stored500/active360）warm 21.9/p95 29.7/max 34.7 通过，但 **cold 73.6ms（另一次59.6ms）>50ms**。有用户游戏并发负载时 cold/部分 max 也可能 >50ms。仍不声称无条件/最坏情况保证。
- **C++20 native（merge `485fc30`，源 `414278c`）**：Pybind11/CPython 扩展；同机同 session 对照（用户游戏仍在后台）block cold 12.7ms / warm avg 5.69 / p95 7.17；densest cold 23.5 / warm avg 10.77 / p95 13.98；360-active stress cold 32.18 / warm avg 13.44 / p95 16.52，全部 tick ≤50ms。当前 native 仅覆盖 terrain elevation/slope、life pass1、movement advance、fast_replace；鸟状态机/boids、繁殖、迁移、离线 catch-up、MessagePack 仍为 Python。只构建 cp313-win_amd64；浮点 parity 误差在 1e-12 容差内，生态/存档测试输出一致；其他 Python/架构需重建扩展。
- 16 local 自然初始密度上限约 272 active；360 active 是合成过密度 stress；`--target-agents 360` 原义是 stored agents。详见 `adventure/ecology/P9_PERF_OPTIMIZATION.md` 与 `P9_VERIFICATION.md` §7。
- 并行 runner 在 `--jobs 12` 下曾出现 2 个 CPU 争用时序 flake（hydrology 时间断言、client view timeout），两个单模块串行均过；如用户正在玩游戏，尽量用 `--jobs 4` 或只跑相关模块；不建议反复全量。
- P8 离线是 **lazy catch-up**：只在再次进入活跃兴趣或作为迁移候选/宿主被探测时按 `updatedAt` gap 做一次有界粗推进；从未再探测的区域不全局后台推进。粗模型不等于活跃精确模拟；>offline_agent_budget=128 的 agents 确定性截断。
- P7 鸟 `populations["bird"]` 已改为**存活个体数**（旧 P2 的“对”语义已迁移）；群上限 6，少于 6 可自然波动；P8 迁移只针对 macro 狐，不迁移兔子/鸟。
- 当前是 API v5，不兼容旧 v4/v3 进程；更新后需重启游戏 server/client。会话发现文件仍是 JSON，世界存档为二进制 `world.msgpack`；全部游戏 HTTP 请求/响应体为 `application/x-msgpack`、无 JSON fallback。`CHAT_RADIUS=7`（15×15），交互观察仍 5×5。
- 源码目录用户游戏仍在运行时不要杀；不要在没有明确必要时再次执行全量测试。GHC/Haskell 不引入（用户已问，决定纯 Python）。

## 关键设计决定（接手不要改错）

- 纯 Python + 可选 C++ native 加速；`SAVE_FORMAT=7`（二进制 `world.msgpack`，含独立结构后层，不兼容旧存档）；`ECOLOGY_VERSION=5`（不读取旧 v1–v4）；`API_VERSION=5`；策略库仅当前 v4（不迁移旧版）。账号存于世界存档 `accounts` v1，密码只存 verifier，resumeToken 只存 hash。
- 1 cell=1 m²；local 256×256、macro 1024×1024；目标 local 4–10 兔、1–3 对鸟（P7 后按存活个体数记录）、macro 0–1 狐；资源不足可 0。P6 校准：兔 min_age=8/interval=10；狐 `metabolic_scale=2.5/23`、hunger_fraction=.3、feeding_interval_days=.75；基因变异 .02/.04 未上调。
- 注意力：所有事件先写持久日志、低等级不能丢；`actor_said` 自身不触发自己；附近 human 默认 L2、其他 AI 默认 L1 只记录；策略只接受当前 v4，旧版本拒绝而不是迁移。
- 聊天：15×15 公开；持久 200、快照 50；Enter 打开/发送，发送后保持，Esc/失焦关闭；默认完全隐藏，关闭时新消息不会自动弹出。
- 传输：`adventure/wire.py` 与 `adventure-plugin/lib/wire.js` 为零依赖标准 MessagePack 子集；`Content-Type/Accept: application/x-msgpack`；错误也为 binary。
- 打包：必须同时分发 `dist\YamAdventure.exe` 和 `dist\_internal\`；不要回到 onefile（此环境 bootstrap temp 失败）。
- 测试：按改动定向跑相关模块；完整验收用并行 runner 仅必要时跑；用户很在意测试耗时。
- **Native 加速（2026-12-23 用户追加）**：C++20 扩展为可选快路径，纯 Python fallback 保留；分布/打包必须经 `scripts/build-native.ps1 -Inplace` 并确认 `adventure.native.status()` available。本地 `.pyd` 与 `dist` 是构建产物，不入 git；`build-adventure-exe.ps1` 已要求 native。

## 常用命令

```powershell
# 相关定向测试（替换成对应模块）
python scripts/run_adventure_tests.py adventure.tests.test_ecology_p8

# 全量并行（仅最终验收；游戏并发时降低 jobs）
python scripts/run_adventure_tests.py --jobs 4

# PowerShell 包装器
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test-adventure.ps1 -Modules adventure.tests.test_api,adventure.tests.test_chat

# 插件（约 4s）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test-adventure-plugin.ps1

# 性能
python scripts/benchmark_ecology_tick.py --active-mode densest
python scripts/benchmark_ecology_tick.py --active-mode densest --stress-active-agents 360

# 打包与冻结 server 冒烟
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-native.ps1 -Inplace
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-adventure-exe.ps1
python scripts/smoke-adventure-exe.py

# native parity/回归（当前 9 tests OK；用户游戏并发时注意 CPU）
python -m unittest adventure.tests.test_native_acceleration
YAM_NATIVE=0 python -c "from adventure.native import status; print(status())"
```

## 工作区 / 分支

- `E:\projects\ds_work\yam`：main（P0–P9、native、账号多人均已合入；本状态文档提交后继续同步）。
- 已合入分支：`yam-wt-entities` 的 `feature/ecology-p5/p6/p7/p8/perf`；`_scratch/wt-ecology` 的 `feature/chat-backend`、`binary-wire`、`test-runner`、`ecology-p9`、`packaging-fix`；`yam-wt-ui-map` 的 `feature/chat-enter-dialog`、`binary-client-ui`、`ecology-debug-ui`；`yam-wt-inventory` 的 `dialogue-attention`、`binary-wire-plugin`。
- Native 工作：`_scratch/wt-native`，`feature/native-ecology` 已合入（`414278c`）；主工作区已重建 `adventure/native/_native.cp313-win_amd64.pyd` 与 onedir `dist`，exe smoke 已确认 native 加载。
- 详细验收证据：`adventure/ecology/P9_VERIFICATION.md`、`P9_PERF_OPTIMIZATION.md`、`adventure/ecology/README.md`。
