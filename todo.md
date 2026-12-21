# Windless Land 交接 TODO

> 状态：**开发已暂停，等待接手**。当前 `main` 的功能提交到 `e74673f`（另有本交接文档提交）；没有后台子智能体在运行。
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
| 注意力 | 持久事件日志、AI 自定义 attentionRules/等级/脚本/冷却、`adventure_events` 工具、去重、policy v3 迁移 | `c26d051` |
| P3 | `EntitySpec`/`EntityModule`/`EntityRegistry`；tree、raspberry_bush、rock、stump；实体采集/阻挡/再生数据化；生态角色注册 | `71edba1` |

## 唯一待合并分支

- 分支：`feature/rock-stump-ui`，提交 **`8ab8d16`**（`Draw rock and stump entities in canvas and local map`），**尚未合并、尚未 push**。
  - 工作区：`E:\projects\ds_work\yam-wt-ui-map`，clean。
  - 内容：玩家主画布绘制 rock/stump；M 键地图显示 rock/stump 标记和图例；层级/测试更新。
  - `ui-wading` 报告 `test_ui`、`test_entities_ui`、`test_inventory_ui` 通过；lead 尚未独立复核/合并。
  - 下一步：审查 diff → 在 main 上合并该分支 → 重跑受影响 UI 测试 → push。合并前 main 上 rock/stump 会阻挡玩家但玩家画面/地图看不到它们。

## 未完成

- **P5**：动物个体能量/取食/繁殖/遗传；真实出生、死亡、取食，出生时由两个亲本按概率组合并变异。当前默认物种的 `EnergySpec` / `ReproductionSpec` / 区域人口只是声明和占位，不是真实生活史。
- **P6**：可遗传行为、饥饿/取食/繁殖的选择、小种群漂变限制的验证（不要伪造可见演化）。
- **P7**：鸟的独立种子/昆虫 forage guild、2–6 只小群 boids、飞行/停栖/取食/能量状态。
- **P8**：非活跃区离线粗推进、宏观狐/迁移、活跃兴趣持久化/存档完善、UI/调试/性能；目前 macro 狐只投影到 `homeLocal`，地面代理未生成区块时只用高程/陆地近似，活跃兴趣不持久化。
- **P9**：全量测试、存档回放、能量/承载量/性能验收、打包 exe；当前尚未对最终 main 跑完整 `adventure/tests` 全套，也未重建打包版。

## 待清理的文档/验收

- `adventure/ecology/README.md` 顶部及阶段表仍写着 P4b“进行中”、P3“未完成”；已过时，需要由文档所有者同步为当前状态（P0–P4b、纬度带、注意力、P3 已完成，P5–P9 未完成）。
- 最终合并 `feature/rock-stump-ui` 后补一次完整回归；主分支当前没有未解决的测试失败报告，但**最终全量测试尚未执行**。

## 关键设计决定（接手时不要改错）

- 纯 Python（不使用 C++/Rust 扩展；P9 若性能验收确实不过才重新评估 native）。
- `1 cell = 1 m²`；local 256×256、macro 1024×1024；典型目标 local 4–10 兔、1–3 对鸟，macro 0–1 狐；资源不足可为 0。
- `SAVE_FORMAT` 仍为 5；新存档顶层 `ecology`（当前 version 2），不写顶层 `creatures`；旧 `creatures` 读取忽略；新动物/区域旧存档按需生成。旧 P2 v1 区域 `food_web=None`，保留原有 forage/population/agents，不重抽。
- P2 校准：`RABBIT_TURNOVER_RATE=0.35/day` 是为 macro 狐 0–1 的游戏校准，不是文献值；P5/P6 必须用真实出生/死亡/行为再验证。默认平台值 `1.0/0.70/0.40/0.15/0.05`，边界 smoothstep，半过渡宽 `0.15 × min(相邻带宽)`。
- 纬度带：五带从赤道向南北对称；四带宽基准 `1024 chunk = 16384 格`，独立 ±2%；赤道=热带中心，随机 `[0, 5×热带带宽)`；`y=0` 无特殊；遥远之地无限。**直接在 terrain-v2 上更新**，未新增 generator ID：已生成区块保留，旧世界新生成区块的温度/水文（温度进入 hydrology source）可能不同，存档格式不变。
- 注意力（用户明确要求）：**所有事件先写日志，不能因低等级丢弃**；AI 配置 `attentionRules`、等级 0–4（4=special）、低等级声明式脚本；当前默认地形 L1 仍会进日志；去重只影响通知/脚本，重复事件仍保留并标 `duplicateOf`。持久日志在 `adventure-plugin/data/event-log/`，默认 500 条，AI 可设 50–5000；`adventure_events` 查询/单事件 override；`adventure_event_policy` 配置规则/旧按类型规则/retention。策略 v3，旧 v2 自动迁移；直接解析策略 JSON 的外部脚本需接受 v3。
- P3：`EntityManager` 生成/阻挡/采集/再生按 `EntitySpec` 分派；tree/bush 旧 seed label、ID、位置、变体保持；旧已 populated 区块**不补放** rock/stump；新生成区块才放四类实体。rock/stump 是 structure、阻挡、不可采、无再生。
- 玩家地图：M 键由 `ui.py` 的 MainWindow/MapWindow 管理，161×101 用现有 `/api/world/view`，不新增 HTTP 路由；地图请求不覆盖主视野，每 1.6s 刷新（风险：冷区块生成开销）。AI 地图 glyph：`T` tree、`R` rock、`S` stump、`B/b` 树莓成熟/未成熟、`r/v/f` 兔/鸟/狐，`A/H/C` 角色，`E/?` 未知实体/生物。

## 已知风险 / 未决

- P2 压力场景（16 活跃区、352 合成个体）冷启动和个别 tick 曾超过 50ms；默认 P2 人口场景平均/p95 达标。P8/P9 需验收性能。
- P4b `RegionHabitat` 的 humidity/flow 仍是陆地比例粗代理，terrain 只近似提供 grass/wetland/ocean；river/stream 等未采样。默认物种能工作，自定义物种生境过滤只是近似。
- 现有实体 UI 的 rock/stump 绘制仅在待合并的 `feature/rock-stump-ui`。
- P3 `EntityRegistry` 默认按 terrain-v2 的 terrain 模块校验；自定义 generator 需注入对应 `entity_registry`/`terrain_registry`。`harvest_item` 已数据化，但 inventory 目前只支持 raspberry/flower。
- 去重窗口是内存态（重启后重置）；重复事件滑动续窗；插件停机期间事件不补录。
- 旧 P0 文档和部分阶段状态可能滞后，见上。

## 测试命令与最近结果

```powershell
# 插件（最近一次：98 tests pass）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test-adventure-plugin.ps1

# 生态 + P3 实体模块（在 P3 分支独立运行 87 tests OK）
python -m unittest adventure.tests.test_entity_modules adventure.tests.test_ecology_core adventure.tests.test_ecology_foodweb adventure.tests.test_ecology_p2 adventure.tests.test_ecology_p4b

# 地形/纬度（latitude 分支运行时 113 tests OK）
python -m unittest discover -s adventure/terrain/tests -t .

# UI（离屏；P3 UI 分支报告通过）
$env:QT_QPA_PLATFORM = 'offscreen'
python -m unittest adventure.tests.test_ui adventure.tests.test_entities_ui adventure.tests.test_inventory_ui -q

# 完整主套件（耗时长，P9 需要；最近未在最终 main 上完整重跑）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test-adventure.ps1
```

## 工作区 / 分支

- `E:\projects\ds_work\yam`：main（clean，e74673f + 交接文档）。
- `E:\projects\ds_work\yam-wt-ui-map`：`feature/rock-stump-ui`，**待合并**，8ab8d16。
- 其他 worktree 的分支均已合入 main：`_scratch/wt-ecology`（纬度带）、`_scratch/wt-ecology-docs`（调研）、`yam-wt-entities`（P3）、`yam-wt-inventory`（AI 地图/注意力/rock-stump map）。旧 worktree 可后续清理，不要误删未合并的 `yam-wt-ui-map`。

## 接手后的最短路径

1. 审查并合并 `feature/rock-stump-ui`（8ab8d16），补跑 UI 测试。
2. 同步过时文档状态（`adventure/ecology/README.md` 等）。
3. 以 P5 → P6 为主线继续；P7 可并行设计鸟的独立 forage/boids；之后 P8、P9 全量与打包。
