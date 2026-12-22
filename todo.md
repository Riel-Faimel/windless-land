# Windless Land 交接 TODO

> 状态：**P6 已完成，可开始 P7**。当前 `main` 为 `8eab6ab`（本状态更新随后提交）；没有已知未合并的功能分支。
> 仓库：`E:\projects\ds_work\yam`；远端 `origin/main` 已同步。

## 已完成并合入 main

| 阶段 | 内容 | 提交 |
|---|---|---|
| P0 | 生态设计文档与文献（`adventure/ecology/README.md`、`LITERATURE.md`） | `2295ac6`、`28e9b15`、`b1bc857` |
| P1 | 生态 spec / `EcologyRegistry` / `RegionKey` / `RegionRandom` / benchmark | `327e324` |
| P2 | 区域承载量、草场、活跃兴趣 TTL（60s/16 区）、存档 `ecology`、取消每区块刷生物 | `f8fa443` |
| P4 | 纯区域食物网抽样（生境、概率、禁止链接、DAG、持久化） | `41e799e` |
| P4b | 食物网接入 P2 区域状态/存档，按 web 限制草场和人口；ecology v2、旧 v1 区域保留 legacy 不重抽 | `0286ae2` |
| 地形 | 种子派生的五带随机纬度、温度平台+连续过渡；研究文档 `adventure/terrain/LATITUDE_TEMPERATURE.md` | `7b2925d`、`e142e84` |
| AI 地图 | `adventure_get_state`/move/join 地图显示实体/生物、图例、数量/nearest/details | `fbdb4ec`、`1b34988` |
| 玩家地图 | M 键打开非模态图形本地地图：161×101、自动刷新、图例、角色/树/树莓/动物标记 | `1928c88` |
| 注意力 | 持久事件日志、AI 自定义 attentionRules/等级/脚本/冷却、`adventure_events` 工具、去重、policy v3/v4 迁移 | `c26d051`、`5284395` |
| P3 | `EntitySpec`/`EntityModule`/`EntityRegistry`；tree、raspberry_bush、rock、stump；实体采集/阻挡/再生数据化；生态角色注册 | `71edba1` |
| 玩家 UI | 主画布和 M 键地图绘制 rock/stump、图例、层级与测试 | `8ab8d16` |
| 游戏内对话 | 附近公开聊天：服务端持久 chat/audience、`actor_said` AI 事件+默认人类唤醒、Enter 聊天 UI | `eb46b24`、`5284395`、`738e158` |
| P5 | 兔/狐个体能量、真实取食/捕食、两亲本繁殖、遗传变异、v3 存档与 v1/v2 迁移 | `2acc44b` |
| P6 | 可遗传行为选择验证与默认校准：`gene_effect_floor/span`、`metabolic_scale`、兔/狐生命史校准、小种群漂变边界 | `997273b` |
| 传输/聊天 v2 | Enter 才显示的聊天对话框、对话范围 15×15（`CHAT_RADIUS=7`）、全部游戏 HTTP API 改 MessagePack 二进制 v4、Python/Node 客户端同步、共享 wire/HTTP 测试 fixture | `0427350`、`57e14c6`、`497321e`、`d0c94ab`、`8eab6ab` |

## 当前进行中分支

- 当前没有正在进行的实现分支；P5/P6、聊天 UI、二进制传输分支均已合并进 main。

## 未完成

- **P7**：鸟的独立种子/昆虫 forage guild、2–6 只小群 boids、飞行/停栖/取食/能量状态。
- **P8**：非活跃区离线粗推进、宏观狐/迁移、活跃兴趣持久化/存档完善、UI/调试/性能；目前 macro 狐只投影到 `homeLocal`，地面代理未生成区块时只用高程/陆地近似，活跃兴趣不持久化。
- **P9**：全量测试、存档回放、能量/承载量/性能验收、打包 exe；当前尚未对最终 main 跑完整 `adventure/tests` 全套，也未重建打包版。

## 待清理的文档/验收

- `adventure/ecology/README.md` 顶部及阶段表仍滞后；`adventure/ARCHITECTURE.md` 仍有旧描述（如 `_request_json`、插件策略库 v3、旧事件类型列表）。需要同步为当前状态（P0–P6、聊天、地图、注意力、二进制 v4 已完成，P7–P9 未完成）。
- 主分支当前没有未解决的测试失败报告，但**最终全量测试尚未执行**，也尚未重建打包版（P9）。

## 关键设计决定（接手时不要改错）

- 纯 Python（不使用 C++/Rust 扩展；P9 若性能验收确实不过才重新评估 native）。
- `1 cell = 1 m²`；local 256×256、macro 1024×1024；典型目标 local 4–10 兔、1–3 对鸟，macro 0–1 狐；资源不足可为 0。
- `SAVE_FORMAT` 仍为 5；顶层 `ecology` 当前为 version 3（P5 个体字段；P6 无持久化字段；兼容 v1/v2），另有可选 `chat`（200 条持久、view/observe 最近 50 条、`CHAT_RADIUS=7` 即 15×15 audience）。不写顶层 `creatures`；旧 `creatures` 读取忽略；旧 v1/v2 兔/狐 agent 加载时一次性迁移。旧 P2 v1 区域 `food_web=None`，保留原有 forage/population/agents，不重抽。
- **传输协议 v4**：所有游戏 HTTP 请求/响应体是标准 MessagePack（`application/x-msgpack`，`adventure/wire.py` 与 `adventure-plugin/lib/wire.js` 零依赖子集；不支持的类型必须明确失败），没有 JSON fallback；URL/查询串/Authorization 头和 session 文件仍文本/JSON。API_VERSION=4，旧 v3 客户端/插件不再支持。
- P2/P6 校准：`RABBIT_TURNOVER_RATE=0.35/day` 仍只是 macro 狐 0–1 的初始容量输入，不是 P5/P6 的真实出生率；P5/P6 真实出生/死亡/选择。P6 默认兔 min_age=8、interval=10；狐 metabolic_scale=2.5/23、hunger_fraction=.3、feeding_interval_days=.75。P6 基因系数 `floor + span*g`，默认 .5/1.0；默认变异率 .02/.04 未上调。默认平台温度值 `1.0/0.70/0.40/0.15/0.05`，边界 smoothstep，半过渡宽 `0.15 × min(相邻带宽)`。
- 纬度带：五带从赤道向南北对称；四带宽基准 `1024 chunk = 16384 格`，独立 ±2%；赤道=热带中心，随机 `[0, 5×热带带宽)`；`y=0` 无特殊；遥远之地无限。**直接在 terrain-v2 上更新**，未新增 generator ID：已生成区块保留，旧世界新生成区块的温度/水文（温度进入 hydrology source）可能不同，存档格式不变。
- 注意力（用户明确要求）：**所有事件先写日志，不能因低等级丢弃**；AI 配置 `attentionRules`、等级 0–4（4=special）、低等级声明式脚本；当前默认地形 L1 仍会进日志；去重只影响通知/脚本，重复事件仍保留并标 `duplicateOf`。持久日志在 `adventure-plugin/data/event-log/`，默认 500 条，AI 可设 50–5000；`adventure_events` 查询/单事件 override；`adventure_event_policy` 配置规则/旧按类型规则/retention。策略 v4，旧 v2/v3 自动迁移；直接解析策略 JSON 的外部脚本需接受 v4。`actor_said` 为对话事件；默认 attentionRule 让附近 human 发言 L2 唤醒，其他 AI 发言 legacy L1 记录不唤醒。
- P3：`EntityManager` 生成/阻挡/采集/再生按 `EntitySpec` 分派；tree/bush 旧 seed label、ID、位置、变体保持；旧已 populated 区块**不补放** rock/stump；新生成区块才放四类实体。rock/stump 是 structure、阻挡、不可采、无再生。
- 玩家地图：M 键由 `ui.py` 的 MainWindow/MapWindow 管理，161×101 用现有 `/api/world/view`，不新增 HTTP 路由；地图请求不覆盖主视野，每 1.6s 刷新（风险：冷区块生成开销）。AI 地图 glyph：`T` tree、`R` rock、`S` stump、`B/b` 树莓成熟/未成熟、`r/v/f` 兔/鸟/狐，`A/H/C` 角色，`E/?` 未知实体/生物。

## 已知风险 / 未决

- P2 压力场景（16 活跃区、352 合成个体）冷启动和个别 tick 曾超过 50ms；默认 P2 人口场景平均/p95 达标。P8/P9 需验收性能。
- P4b `RegionHabitat` 的 humidity/flow 仍是陆地比例粗代理，terrain 只近似提供 grass/wetland/ocean；river/stream 等未采样。默认物种能工作，自定义物种生境过滤只是近似。
- P6 选择证据主要是合成种群的 foraging；小种群漂变主导，没有伪收敛。默认多代会波动，部分 host local 仍会兔耗尽/狐灭绝（P8 迁移前无法跨宿主）；冷首 tick 偶发 >50ms（P9 性能验收）。离散 tick 每步最多一次繁殖/捕食，行为仍用游荡代理（非 boids）。
- P3 `EntityRegistry` 默认按 terrain-v2 的 terrain 模块校验；自定义 generator 需注入对应 `entity_registry`/`terrain_registry`。`harvest_item` 已数据化，但 inventory 目前只支持 raspberry/flower。
- 去重窗口是内存态（重启后重置）；重复事件滑动续窗；插件停机期间事件不补录。
- 聊天只有附近 15×15 公开频道（`CHAT_RADIUS=7`）；说 `say` 现在立即保存；UI 为最多 50 条（服务端持久 200）；对话框默认隐藏，Enter 打开、Esc 关闭，发送后保持打开（继续输入），地图窗口内不能聊天。
- API v4 不兼容旧 v3 进程：升级代码后需重启游戏服务端；已打开的旧服务端/客户端会因 apiVersion/Content-Type 不匹配失败。无正在运行的游戏会话时只需新开。
- 旧 P0 文档和部分阶段状态可能滞后，见上。

## 测试命令与最近结果

```powershell
# 插件（最近一次：120 tests pass，约 4.8s；单次 node --test）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test-adventure-plugin.ps1

# 生态 P0–P6（98 tests OK，P6 选择测试 6 项）
python -m unittest adventure.tests.test_ecology_core adventure.tests.test_ecology_foodweb adventure.tests.test_ecology_p2 adventure.tests.test_ecology_p4b adventure.tests.test_ecology_p5 adventure.tests.test_ecology_p6

# 二进制 wire + API（12 + 12 tests OK；共享模板后 test_api 约 26.5s）
python -m unittest adventure.tests.test_wire adventure.tests.test_api

# 聊天（10 tests OK；半径 7 边界已更新）
python -m unittest adventure.tests.test_chat

# 客户端/会话/UI 子集（binary client 任务：41 tests + 94 tests OK，共 135）
$env:QT_QPA_PLATFORM = 'offscreen'
python -m unittest adventure.tests.test_client adventure.tests.test_remote_session adventure.tests.test_inventory_session adventure.tests.test_ui adventure.tests.test_entities_creatures adventure.tests.test_entities_ui adventure.tests.test_inventory_ui -q

# 地形/纬度（latitude 分支运行时 113 tests OK）
python -m unittest discover -s adventure/terrain/tests -t .

# UI（离屏；P3 UI 分支报告通过）
$env:QT_QPA_PLATFORM = 'offscreen'
python -m unittest adventure.tests.test_ui adventure.tests.test_entities_ui adventure.tests.test_inventory_ui -q

# 完整主套件（耗时长，P9 需要；最近未在最终 main 上完整重跑）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test-adventure.ps1
```

## 工作区 / 分支

- `E:\projects\ds_work\yam`：main（clean，8eab6ab + 本状态文档提交）。
- `yam-wt-entities`：`feature/ecology-p6`（已合入）；`_scratch/wt-ecology`：`feature/binary-wire`（已合入）；`yam-wt-inventory`：`feature/binary-wire-plugin`（已合入）/`feature/binary-wire-smoke`（smoke only）；`yam-wt-ui-map`：`feature/binary-client-ui`（已合入）。
- 游戏服务端/插件已重载为 binary v4；当前没有运行中的游戏 session（`saves/session.json` 不存在）。

## 接手后的最短路径

1. 下一步做 P7：鸟群（独立种子/昆虫 forage guild、2–6 只小群 boids、飞行/停栖/取食/能量）。
2. 同步过时文档状态（`adventure/ecology/README.md`、`adventure/ARCHITECTURE.md` 等）。
3. 之后 P8/P9：离线/宏观狐迁移/性能验收、最终全量测试与打包。
