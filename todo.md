# Windless Land 交接 TODO

> 状态：**开发进行中，P6 进行中**。当前 `main` 的功能提交到 `e91a493`（本状态更新随后提交）；`entities-creatures` 正在 `feature/ecology-p6` 上实现 P6。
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

## 当前进行中分支

- **P6**：`feature/ecology-p6`，工作区 `E:\projects\ds_work\yam-wt-entities`，由 `entities-creatures` 实现中（尚未提交）。起点 `e91a493`。
- 当前没有其他待合并分支；P5 与聊天/地图分支均已合入 main。

## 未完成

- **P6（进行中）**：可遗传行为、饥饿/取食/繁殖的选择、小种群漂变限制的验证（不要伪造可见演化）；并校准 P5 默认兔/狐动态（当前样例中狐可能很快吃光 host 兔后饿死）。
- **P7**：鸟的独立种子/昆虫 forage guild、2–6 只小群 boids、飞行/停栖/取食/能量状态。
- **P8**：非活跃区离线粗推进、宏观狐/迁移、活跃兴趣持久化/存档完善、UI/调试/性能；目前 macro 狐只投影到 `homeLocal`，地面代理未生成区块时只用高程/陆地近似，活跃兴趣不持久化。
- **P9**：全量测试、存档回放、能量/承载量/性能验收、打包 exe；当前尚未对最终 main 跑完整 `adventure/tests` 全套，也未重建打包版。

## 待清理的文档/验收

- `adventure/ecology/README.md` 顶部及阶段表仍滞后；`adventure/ARCHITECTURE.md` 的插件段落仍写策略库 v3（实际已 v4）。需要同步为当前状态（P0–P5、聊天、地图、注意力已完成，P6–P9 未完成）。
- 主分支当前没有未解决的测试失败报告，但**最终全量测试尚未执行**，也尚未重建打包版（P9）。

## 关键设计决定（接手时不要改错）

- 纯 Python（不使用 C++/Rust 扩展；P9 若性能验收确实不过才重新评估 native）。
- `1 cell = 1 m²`；local 256×256、macro 1024×1024；典型目标 local 4–10 兔、1–3 对鸟，macro 0–1 狐；资源不足可为 0。
- `SAVE_FORMAT` 仍为 5；顶层 `ecology` 当前为 version 3（P5 个体字段；兼容 v1/v2），另有可选 `chat`（200 条持久、view/observe 最近 50 条、8 格 audience）。不写顶层 `creatures`；旧 `creatures` 读取忽略；旧 v1/v2 兔/狐 agent 加载时一次性迁移。旧 P2 v1 区域 `food_web=None`，保留原有 forage/population/agents，不重抽。
- P2 校准：`RABBIT_TURNOVER_RATE=0.35/day` 是为 macro 狐 0–1 的游戏校准，不是文献值；P5/P6 必须用真实出生/死亡/行为再验证。默认平台值 `1.0/0.70/0.40/0.15/0.05`，边界 smoothstep，半过渡宽 `0.15 × min(相邻带宽)`。
- 纬度带：五带从赤道向南北对称；四带宽基准 `1024 chunk = 16384 格`，独立 ±2%；赤道=热带中心，随机 `[0, 5×热带带宽)`；`y=0` 无特殊；遥远之地无限。**直接在 terrain-v2 上更新**，未新增 generator ID：已生成区块保留，旧世界新生成区块的温度/水文（温度进入 hydrology source）可能不同，存档格式不变。
- 注意力（用户明确要求）：**所有事件先写日志，不能因低等级丢弃**；AI 配置 `attentionRules`、等级 0–4（4=special）、低等级声明式脚本；当前默认地形 L1 仍会进日志；去重只影响通知/脚本，重复事件仍保留并标 `duplicateOf`。持久日志在 `adventure-plugin/data/event-log/`，默认 500 条，AI 可设 50–5000；`adventure_events` 查询/单事件 override；`adventure_event_policy` 配置规则/旧按类型规则/retention。策略 v4，旧 v2/v3 自动迁移；直接解析策略 JSON 的外部脚本需接受 v4。`actor_said` 为对话事件；默认 attentionRule 让附近 human 发言 L2 唤醒，其他 AI 发言 legacy L1 记录不唤醒。
- P3：`EntityManager` 生成/阻挡/采集/再生按 `EntitySpec` 分派；tree/bush 旧 seed label、ID、位置、变体保持；旧已 populated 区块**不补放** rock/stump；新生成区块才放四类实体。rock/stump 是 structure、阻挡、不可采、无再生。
- 玩家地图：M 键由 `ui.py` 的 MainWindow/MapWindow 管理，161×101 用现有 `/api/world/view`，不新增 HTTP 路由；地图请求不覆盖主视野，每 1.6s 刷新（风险：冷区块生成开销）。AI 地图 glyph：`T` tree、`R` rock、`S` stump、`B/b` 树莓成熟/未成熟、`r/v/f` 兔/鸟/狐，`A/H/C` 角色，`E/?` 未知实体/生物。

## 已知风险 / 未决

- P2 压力场景（16 活跃区、352 合成个体）冷启动和个别 tick 曾超过 50ms；默认 P2 人口场景平均/p95 达标。P8/P9 需验收性能。
- P4b `RegionHabitat` 的 humidity/flow 仍是陆地比例粗代理，terrain 只近似提供 grass/wetland/ocean；river/stream 等未采样。默认物种能工作，自定义物种生境过滤只是近似。
- P5 默认动态可能剧烈波动（host 3 兔被狐吃光、草耗尽的兔群回落）；P6 要校准/验证。离散 tick 每步最多一代/次捕食，行为仍用游荡代理（非 boids）。
- P3 `EntityRegistry` 默认按 terrain-v2 的 terrain 模块校验；自定义 generator 需注入对应 `entity_registry`/`terrain_registry`。`harvest_item` 已数据化，但 inventory 目前只支持 raspberry/flower。
- 去重窗口是内存态（重启后重置）；重复事件滑动续窗；插件停机期间事件不补录。
- 聊天只有附近 8 格公开频道；说 `say` 现在立即保存；UI 为最多 50 条（服务端持久 200）；地图窗口内不能聊天。
- 旧 P0 文档和部分阶段状态可能滞后，见上。

## 测试命令与最近结果

```powershell
# 插件（最近一次：111 tests pass）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test-adventure-plugin.ps1

# 生态 + P5（92 tests OK）
python -m unittest adventure.tests.test_ecology_core adventure.tests.test_ecology_foodweb adventure.tests.test_ecology_p2 adventure.tests.test_ecology_p4b adventure.tests.test_ecology_p5

# 聊天后端（10 tests OK）与聊天 UI（相关子集/端到端曾通过）
python -m unittest adventure.tests.test_chat

# 地形/纬度（latitude 分支运行时 113 tests OK）
python -m unittest discover -s adventure/terrain/tests -t .

# UI（离屏；P3 UI 分支报告通过）
$env:QT_QPA_PLATFORM = 'offscreen'
python -m unittest adventure.tests.test_ui adventure.tests.test_entities_ui adventure.tests.test_inventory_ui -q

# 完整主套件（耗时长，P9 需要；最近未在最终 main 上完整重跑）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test-adventure.ps1
```

## 工作区 / 分支

- `E:\projects\ds_work\yam`：main（clean，e91a493 + 本状态文档提交）。
- `E:\projects\ds_work\yam-wt-entities`：`feature/ecology-p6`，**P6 进行中**。
- `_scratch/wt-ecology`：`feature/chat-backend` 已合入 main（eb46b24）；`_scratch/wt-ecology-docs`：调研已合入；`yam-wt-inventory`：对话事件/rock-stump map 已合入；`yam-wt-ui-map`：聊天 UI/rock-stump UI 已合入。

## 接手后的最短路径

1. 等待并审查 `entities-creatures` 的 P6 提交（`feature/ecology-p6`），再合并。
2. 同步过时文档状态（`adventure/ecology/README.md`、`adventure/ARCHITECTURE.md` 等）。
3. 以 P7 → P8 → P9 为主线继续；P7 是鸟群，P8/P9 为离线/宏观/UI/性能验收与打包。
