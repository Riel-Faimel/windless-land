# 草地生态：文献依据与设计取舍（P0 调研）

> **状态：P0 设计阶段调研（后续已部分实现）。** 本文记录调研结论、参数范围和取舍，**不表示所有阶段已实现**；具体实现与已批准设计见 [`README.md`](README.md)。P0/P1/P2 与 P4 抽样模块已合入；P4 与区域状态集成在 P4b 进行中（未完成）；P3/P5/P6/P7/P8/P9 未完成。P2 已实现的游戏校准值见 README §9.4；文中其余“建议/初始值/范围”仍是设计/校准输入，不是已生效的运行时参数。
>
> 本文与 README 的分工：README 是已批准的设计契约；本文是长期追溯用的科学依据。若两者冲突，以 README 的设计决定为准；若未来实现改变了参数或语义，应同时更新两份文档。

## 1. 范围与核心结论

本调研服务于“草地稀疏、少量个体、可解释、可演进”的游戏目标，重点回答：草、树、灌木如何归类；草地能量如何变成兔/狐承载量；食物网如何抽样；动物行为与遗传如何收敛；鸟如何加入；无限网格下区域如何划；模块如何扩展。

核心结论：

1. **用“营养角色 × 表示形式”两轴替代“环境/实体/植被/动物”四层互斥类型。** 草是场生产者，树/灌木是生产者实体，碎石/木桩是结构实体，兔/狐/鸟是消费者代理；湿地/气候是生境上下文。
2. **草地承载量必须由生产量而非存量决定。** 1 格草地可以是一个能量单位，但必须有有限再生、取食上限、能量维持和死亡/繁殖，否则必然出现“无限兔子”或数值崩溃。
3. **狐的数量应来自兔子的生产量/周转量，而不是站着的兔子数量。** 没有兔子繁殖，就没有持续狐种群；狐在真实生态中需要远大于局部兔区的家域。
4. **食物网应是区域物种池 + 食性声明 + 概率连边的图，不是硬编码链。** 生态位模型、体型/食性约束、forbidden links 和物种-面积关系可提供成熟的结构先验。
5. **“饥饿淘汰”只有在有可遗传变异、繁殖和稳定选择压时才构成演化。** 小种群下漂变会压倒选择；可见的个体演化不应作为少量动物版本的承诺。
6. **鸟是独立食种子/昆虫的 guild，不是草→兔→狐链的附件。** 少量鸟可以 2–6 只小群做 boids，但不能按当前高密度生成。
7. **区域和家域是设计单位，不是区块。** 局部 256×256（约 6.55 ha）、宏观 1024×1024（约 105 ha）是游戏压缩；真的狐家域通常更大。

## 2. 类型：环境不是生态层，实体不是营养级

生态学中的生产者、消费者、分解者是**营养角色**；“场/实体/个体代理”是建模表示方式。二者不是同一维度：

| 对象 | 营养角色 | 表示 | 说明 |
|---|---|---|---|
| 草 | 生产者 | 场 | 不做个体追踪，但仍是生产者/资源；有生物量、再生、取食 |
| 树/灌木/树莓丛 | 生产者 | 实体 | 可提供结构/遮蔽，也可作为生产者；v1 食物网主要用草/forage |
| 碎石/木桩 | 结构 | 实体 | 不进入食物网；影响移动、遮蔽、巢址、微生境 |
| 兔/狐/鸟 | 消费者 | 个体代理 | 有能量、取食、移动、繁殖、可遗传属性 |
| 湿地/气候 | 生境上下文 | 场/上下文 | 不是营养角色；影响适生性、生产力、物种池 |
| 分解者/凋落物 | 分解者 | 场或代理 | 角色保留；v1 不模拟；系统按开放系统处理 |

- **环境**是地形、气候、水文、土壤等上下文，不是“第四种生物”。把草叫“环境”会同时丢掉它的生产者角色和可采食资源角色。
- **实体**是离散对象的表示方式，不是营养级；树/灌木既是生产者又是实体，这没有问题。碎石/木桩不是生产者，只是结构。
- **生成管线**仍可按“地形/生境 → 无生命实体/结构 → 生产者 → 消费者”展开；这是生成/渲染顺序，不是类型系统。
- **分解者**在 v1 不模拟。没有分解者时，草再生相当于外部能量输入，凋落物/尸体离开模型；这需要明确说明系统是开放的。

依据：Chapin 等对生态系统生产者/消费者/分解者的框架 [1]；Jones 等“生态系统工程师”说明生物体可改变栖息地结构而非只参与营养流 [2]。后者支持“树/灌木/木桩作为结构实体”的直觉，但本文不把它当作营养级分类。

## 3. 草地能量、承载量与数量级

### 3.1 为什么不能用“草存量 → 兔子数”

草地净初级生产力（NPP）随气候、草地类型和管理方式变化很大；用峰值活生物量估计 NPP 常会低估 2–5 倍 [3]。更重要的是，**承载量是流量平衡**：草的生产速率支持的是消费者的维持/繁殖消耗，而不是“现在站着多少草”。如果只用存量，草会被一次吃光，或者为了不崩溃把再生率调到无限。

建议的最小关系：

```text
A_grass = 区域中可采食草/forage 格数
g       = 每日再生率（占最大生物量的比例）
η_H     = 草 → 兔的传递效率
d_R     = 每只兔的日能量需求
K_R     = A_grass × g × η_H / d_R

P_R     = K_R × μ_R                # 兔的生产量/周转量
K_F     = P_R × η_C / d_F          # 狐的承载量；d_F 用兔当量/天
```

- **`K_F` 依赖 `P_R`，不是 `K_R`。** 如果 `μ_R≈0`（没有出生/周转），狐没有持续食物流。P2 已有宏观区容量/投影（P2 的 `RABBIT_TURNOVER_RATE=0.35/day` 是游戏校准）；若周转为 0，P2 宏观容量为 0，P8 才可能提供跨区临时访客/迁移，不能让它常驻一个没有兔子繁殖的局部区。
- **必须限制存量、再生、取食**：草有最大值；再生不能超过最大值；每只兔每天有摄入上限；取食导致局部草减少；能量不足死亡；达到阈值繁殖。否则公式只是把“无限兔子”换个写法。
- **传递效率不是单一常数**：经典“10%”来自 Lindeman 的营养级传递概念 [4]；但近年的全球综合显示能量传递效率平均约 5.9%，陆地系统约 1.5%，内温动物、植食者、高营养级通常更低 [5]。**本游戏先取 5% 作为稀疏草地的保守初值，2–10% 作为可调范围**；这不是自然定律，而是游戏校准。
- **异速标度只用来给新物种默认值**：基础代谢约随体重 `M^0.75` 变化 [6]；野外代谢率（FMR）通常更高 [7]；哺乳动物种群密度随体重下降（草食哺乳动物生态密度约 `M^-0.75`）[8]。已有实测值的兔/狐优先用实测值，不要只靠异速公式。

### 3.2 兔/狐/鸟的实测量级

- 野生欧洲兔的维持可消化能约 **450 kJ day⁻¹ kg⁻¹ LW^0.75**；2 kg 个体约 **756 kJ/day**，采食量约 65–80 g/kg 体重/天 [9]。饥饿/活动会提高需求，游戏可在此基础上乘一个活动系数。
- 红狐野外代谢率约 **1,681–2,328 kJ/day**（5–6 kg 个体）[10]。可以把 2.3 MJ/day 作为活跃日需求、1.7 MJ/day 作为低活动需求；游戏应可配置。
- 小型雀形目鸟类的 FMR 在数十至约百 kJ/day 量级（取决于体重、季节、活动；Nagy 等的 FMR 综述 [7]）；飞行成本高，必须有停栖/取食状态。
- **1 GEU = 1 个成熟草格的可食生物量**。可选的游戏校准是 `1 GEU ≈ 100 kJ`；这不是测量值，只是让 `A_grass × g × η / d` 与目标数量级对齐的参数。若格面积、草种、季节改变，重新校准。

### 3.3 一个可复核的量级示例

假设 1 格=1 m²、256 区域约 6.55 ha、草覆盖 50%（32,768 格）、`g=0.05/day`、`η_H=0.05`、`1 GEU≈100 kJ`、兔需求 756 kJ/day：

- 草生产 = `32,768 × 100 × 0.05 = 163,840 kJ/day`；
- 兔可用 = `163,840 × 0.05 = 8,192 kJ/day`；
- `K_R ≈ 8,192 / 756 ≈ 10.8` 只兔。

若 `η_H=0.015`，`K_R≈3.2`；若 `g` 或草覆盖下降，承载量下降。这个范围与“局部 4–10 只兔”的稀疏目标一致。P2 保留狐活跃日需求 **2.3 MJ/day**（在 `1 GEU≈100 kJ`、兔 756 kJ/day 下约 **3.04 兔当量/day**），并把兔周转率校准为 **`RABBIT_TURNOVER_RATE=0.35/day`**；在 1024 区域（约 16 倍局部面积）得到约 **0.99 只狐**的宏观容量，符合 0–1 目标。**旧示例中的 `2%/day` 与 `0.16 只兔/day` 组合不相容：`0.16` 不是 2.3 MJ/day 的兔当量，不能与 2.3 MJ/day 同时使用；若保留 2%/day 并改用 3.04 兔当量/day，宏观容量只有约 0.06 只狐。** 0.35/day 是 P2 游戏校准，不是文献测量；P5/P6 会用真实出生/死亡/行为再验证。**这解释了为什么狐要用宏观区而不是局部区**。

以上都是**游戏校准示例**。真实数值和区域大小受气候、土壤、兔/狐种群结构影响很大；不要把这个示例当成物理常数。

### 3.4 混合方案：区域承载量 + 个体模拟

推荐结构：

- **区域层**：草/forage 场（生产量）、区域承载量、物种池/食物网、兔/狐/鸟的区域种群、平均行为特征；
- **活跃个体层**：玩家附近的兔/鸟/狐有位置、能量、饥饿、年龄、可遗传属性；取食/繁殖/死亡真实发生；
- **非活跃区**：P8 用粗粒度离线推进；不保存每个个体，只保留区域状态和平均特征；
- **狐的宏观层**：局部区 256 只负责兔子/鸟和草；狐用 1024 宏观区（P2 已有容量/投影）；P8 做迁移和离线粗推进。

这样既避免“每区块独立刷 0–2 只”的过密，也避免“全地图逐个体”的性能问题。区域/个体混合是游戏近似，不是生态学唯一正确做法；但它在“少量个体可观察”和“长期/大面积可承受”之间折中。

## 4. 食物网：物种池、生态位与 forbidden links

### 4.1 区域物种池

“每个生物声明食物来源，按概率抽进区域物种池，连成食物图”在生态学上接近**区域物种池 + 局地环境过滤 + 概率网络抽样**。建议：

1. 用区域地形、温度、湿度、草/forage 生产力等计算物种适生性；
2. 过滤出候选池；
3. 按区域面积和权重抽 `K` 个物种，而不是全抽；
4. 在抽出的物种内，按食性/体型/生境允许连边，再抽边；
5. 保证消费者至少有一个食物边，剔除无法存活的消费者；
6. 用区域种子固定结果。

**物种-面积关系**：区域越大，支持的物种数通常越多；`K = clamp(round(c·A^z), 3, 10)` 可作为起点，`z≈0.2–0.3`，需校准 [11]。这不是说 6.55 ha 一定要有几个物种，而是给“宏观区比局部区多几种”一个可解释的结构。

**物种池的生态学依据**：Zobel 强调区域物种库/演化-扩散历史对局地物种丰富度的作用 [31]；Hanski 的集合种群理论说明斑块面积和隔离度会影响局地灭绝/定殖 [13]。对本项目，区域物种池属于“区域”，不是区块；区块只显化局部个体。

### 4.2 生态位模型与体型约束

- **Niche model**（Williams & Martinez）[14]：给每个物种一个生态位值，消费者按一个连续取食范围连边；能用简单规则生成较真实的网络度分布。适合做“连接度/多样性的先验”，但不是必须逐条照搬。
- **Allometric diet breadth / 体型约束**（Petchey 等）[15]：用体型、取食方式和可利用性约束食性；适合避免“狐吃草”“小鸟吃成年兔”这类错误。
- **Forbidden links**（Olesen 等）[16]：用性状不匹配显式禁止某些边；原研究是互利网络，但“不能连的边由性状/物候/生境决定”的思想可直接用于食物网。建议显式规则至少包括：
  - `diet_tags` 交集（草/种子/昆虫/兔/鸟等）；
  - 体型比范围（按类群配置，不要一个固定值覆盖所有）；
  - 生境重叠；
  - 取食方式匹配；
  - 禁止自相残杀（除非专门开启）；
  - 禁止“食肉标签吃生产者”等语义错误。

### 4.3 游戏实现建议

- **食物网是区域图，不是区块图**；区块只读取/显化。
- **v1 无环 DAG**：真实食物网常有杂食/环，但游戏第一版用 DAG 可以避免递归能量流和环上的不确定解；这是简化，不是否认真实生态。
- **消费者必须有食物**；如果抽出的猎物不在区域池，消费者要么换备选，要么被剔除；不要出现“有狐无兔”的静默状态。
- **多样性**：不要全抽；建议每区域保留一个小群落（例如 4–8 种，具体 P4 校准），至少包含生产者、草食者、捕食者（若候选池有）。可以有一个“默认演示场景”保证草/兔/狐出现，但引擎本身不硬编码这条链。
- **确定性**：区域坐标 + 世界种子 + `ecology_version`；同一区域从哪个区块进入，结果相同；区块生成顺序不影响。
- **新物种只影响之后生成的新区域**；已有区域保留自己的物种池/食物网。
- **v1 食物网主要用草/forage**；树/灌木先作为结构/生产者实体，不强迫动物食物网立即依赖树。鸟是独立的食种子/昆虫 guild，不接入兔/狐链。

## 5. 行为、饥饿与演化

### 5.1 行为模型

- 每个活跃动物有**能量状态**和**可遗传属性**。饥饿是状态，不是基因；行走意愿/活动性是性状。行为决策应是“状态 × 性状 × 环境”的组合。
- **取食/移动/繁殖/死亡**是实际事件：移动耗能；取食获得能量；能量不足死亡；能量达到阈值并满足年龄条件才繁殖。没有这些，行为没有选择压。
- **最优觅食/活动预算**：动物应倾向离开边际取食率低于平均的斑块（marginal value theorem）[17]；理想自由分布预测个体会在高回报/低竞争斑块间分布 [18]。游戏不需要解析方程，但应有“资源梯度 + 饥饿 + 家域”，而不是纯随机游走。
- **运动生态学**：运动受内部状态、运动能力、外部环境、导航共同影响 [19]；可对应“饥饿 + 行走性状 + 草分布 + 家域”。
- **行为综合征**：活动性、胆量、探索性等可能相关 [20]；不要假设每个行为独立演化。第一版只做 1–2 个主性状（如活动性、探索性），其他用固定参数。

### 5.2 “饥饿淘汰”何时成为演化

“行走意愿基因 + 变异 + 饥饿淘汰”在以下条件下成立：

1. **可遗传**：性状有遗传方差；
2. **有繁殖**：存活/繁殖差异才能传递到下一代；
3. **有选择压**：高活动找到更多食物但耗能高，低活动省能但可能饿死；
4. **有足够种群**：小种群下漂变会压倒选择；
5. **环境稳定/有空间异质性**：食物均匀且无限时，行走性状没有选择差异。

数量遗传的近似：选择响应 `R ≈ h² S`；`h²` 是遗传力，`S` 是选择差。Lande 的选择/漂变模型 [21] 说明小种群漂变不可忽略。只有“淘汰”没有繁殖，不是完整演化；只是对现有变异的选择。

### 5.3 具体建议

- **基因数量**：先 1–2 个（活动性、探索/胆量）；不要一上来做十几个。
- **变异**：按**出生**突变，不按 tick；每个性状 `μ≈0.01–0.05`，步长 `σ≈0.02–0.05`（归一化 0..1）；`h²≈0.3–0.7` 起调。无数值普适，需测试。
- **选择**：能量不足死亡、捕食、繁殖成功；适应度应以终身繁殖成功计，不是当前能量/寿命。
- **权衡**：高活动耗能；高胆量/高探索可能增加风险；没有权衡就没有稳定最优。
- **小种群**：如果只有 3–5 只狐，不要把“个体基因可见变化”作为承诺；把行为特征放在区域/物种级，或增加区域种群规模。漂变是真实限制，不是实现 bug。
- **常见陷阱**：
  - 只淘汰、不繁殖；
  - 性状不可遗传；
  - 性状与适应度无关；
  - 种群太小；
  - 变异率过高（不收敛）或过低（无变异）；
  - 没有空间资源差异/权衡；
  - 以“饥饿”直接当基因；
  - 随机数不可复现；
  - 把“学习”与“遗传”混为一谈。

v1 不做学习/文化传递；P5 先能量/取食/繁殖，P6 再做选择。若以后要“更快适应”，应单独引入学习机制，而不是用遗传替代。

## 6. 鸟：独立 guild 与小群 boids

- 鸟不是“吃草”的，也不是一个单一营养级。草地鸟主要是食种子、食虫或杂食 [22][23]；需要“种子/昆虫”资源，不能直接用草生物量换算。
- **领地/家域**：云雀领地约 1.7–4.5 ha [12]；256 区域约 6.55 ha，可容纳约 1–3 个领地，所以“1–3 对鸟/256”是合理的稀疏目标；48 只/256 是过高密度。
- **少量小群**：2–6 只鸟可以做 boids（separation/alignment/cohesion）[24]；小群用全邻居/最近邻即可，不需要大规模拓扑/StarDisplay 模型 [25][32]。如果以后群更大，再考虑拓扑邻域（固定最近 k 个邻居）[25]。
- **能量/状态**：飞行有能量成本；必须有停栖/取食状态、能量储备、饥饿与死亡；不能永远飞。小型鸟的 FMR 相对体重高，飞行/觅食预算要保守。
- **鸟的食物**：种子/昆虫 forage guild；v1 不要求先有完整昆虫链，但必须明确“种子/昆虫”这一抽象，不能用草能量冒充。鸟不接入兔/狐链；宏观狐（P2 容量/投影、P8 迁移）不以鸟为主要能量来源。
- **视觉/行为模型**：boids 是视觉近似，不是完整鸟类行为模型；P7 先做小群，不承诺大规模群集或完整繁殖生态。

## 7. 空间、家域与区域尺度

经验数量级：

| 对象 | 文献/经验范围 | 来源 |
|---|---|---|
| 兔家域 | 约 2.1–4.2 ha（干旱澳大利亚） | [26] |
| 狐家域 | 约 1.5–10 km²（并有地区差异） | [27] |
| 云雀领地 | 约 1.7–4.5 ha | [12] |
| 草地/农田鸟密度 | 随地区、季节、管理变化很大 | [22][23] |

按 1 格=1 m²：

- 局部 256×256 = 6.55 ha：约 1.5–3 个兔家域、约 1.4–3.8 个云雀领地。
- 宏观 1024×1024 = 105 ha：约 1.05 km²，只相当于狐家域的低端；**狐的 0–1 只/宏观区是压缩近似**，不是精确复现。

P0 之前的占位随机刷法每区块 0–2 只，期望约 0.85 兔/0.75 鸟/0.35 狐。在 1 格=1 m²、256 区域（256 区块）下，期望约 218 兔、192 鸟、90 狐；在 1024 区域（4096 区块）下约 3,482 兔、3,072 鸟、1,434 狐。这与家域数量级严重不符，尤其狐。**设计改为区域承载量，而不是调低每区块概率**；否则仍会有“区块边界/生成顺序”造成的不一致。该旧占位不是新目标，**P2 已移除**。

空间/模拟建议：

- 局部区 256 负责草/兔/鸟；宏观区 1024 负责狐的宏观层；chunk 16 只渲染。
- 活跃兴趣由 view/observe 矩形登记 + TTL（P2 已实现，默认 60 秒/最多 16 个活跃局部区）；只活跃局部区做个体模拟；非活跃区先冻结，P8 再做粗粒度离线推进和迁移（宏观狐的容量/投影已在 P2）。
- 跨区移动/集合种群：区域不是硬边界；个体可以跨区，区域之间用迁移率/斑块面积/隔离度交换；Hanski 的集合种群框架可作为概念依据 [13]。
- 确定性：固定生态 tick；区域坐标 + 世界种子 + `ecology_version`；`RegionRandom`；稳定 ID/排序；存档往返；不使用 wall-clock 作为唯一随机源。若用 wall-clock，必须映射到 tick 并限制 catch-up。
- 存档：静态物种/行为定义可重算；区域状态（草、种群、平均性状、食物网动态变化、tick）和活跃个体需要保存；旧存档没有 `ecology` 时按需生成区域。

## 8. 模块接口与建模方法（设计输入）

这部分不是纯生态学结论，而是把文献/ABM 实践映射到本项目的接口方向：

- 用**物种数据 + 行为系统**，不要每个物种一个类/一个 tick 循环；这能避免引擎物种分支膨胀。ABM/IBM 的实践教材和 ODD 协议强调模型组件、状态变量、更新顺序和可复现记录 [28][29][30]。
- `SpeciesSpec`、`BehaviorSpec`、`GeneSpec`、`HabitatRule`、`EnergySpec`、`ReproductionSpec`、`SpeciesModule`/`BehaviorSystem`、`EcologyRegistry`、`RegionKey`、`RegionRandom` 是 P0 的方向；具体签名 P1 定。
- 默认行为系统：`field_producer`、`sessile_producer`、`structure`、`grazer`、`predator`、`flock`。新物种只加模块/注册；只有真正新的行为才加 `BehaviorSystem`。
- 中央调度器固定阶段顺序（环境/草 → 生产者 → 草食者 → 捕食者 → 繁殖/死亡）；不要让模块各自起 tick/线程。
- 依赖校验：role/representation 合法、生境规则可解析、食性标签有候选、行为/基因已注册、消费者有食物边、参数有效。
- 不使用通用 ECS/任意组件袋/每个物种自定义 tick；P1 先做最小接口，P4–P7 再扩展行为。

这部分的“最小接口”是工程取舍，不是生态学定律；它主要服务于“加一种植物/动物只注册模块，不改引擎物种分支”。

## 9. 文献分歧、游戏选择与已知近似

| 问题 | 文献/经验范围 | 本游戏选择与理由 |
|---|---|---|
| 营养级传递效率 | 经典约 10% [4]；能量平均约 5.9%、陆地约 1.5% [5]；内温/植食者更低 | 初值 **0.05**，测试 2–10%；稀疏草地宁可保守；需要更多动物时先调草再生/区域，不把 10% 当定律 |
| 兔维持能量 | 450 kJ/day/kg^0.75，2 kg 约 756 kJ/day [9] | 用 756 kJ/day 作维持；活跃可乘活动系数；可配置 |
| 狐 FMR | 1.68–2.33 MJ/day [10] | 活跃 2.3 MJ/day、低活动 1.7 MJ/day；可配置 |
| 兔周转率/狐需求 | 无单一普适值；P0 旧例 2%/day 与 0.16 兔/day 不相容，0.16 不是 2.3 MJ/day 的兔当量 | P2 游戏校准：`RABBIT_TURNOVER_RATE=0.35/day`、狐需求约 3.04 兔当量/day；P5/P6 用真实出生/死亡验证 |
| 兔家域 | 2.1–4.2 ha [26] | 256 区域约 6.55 ha，约 1.5–3 个家域 |
| 狐家域 | 1.5–10 km² [27] | 1024 区域约 105 ha，只是低端压缩；P2 宏观容量 0–1 狐，P8 做迁移/离线 |
| 云雀领地 | 1.7–4.5 ha [12] | 256 区域约 1–3 对鸟；不是 48 只 |
| 物种-面积 z | 常见约 0.2–0.3，随类群/尺度变 [11] | 取 0.25 做群落大小缩放；P4 校准 |
| 行为遗传力/变异率 | 无普适值，依赖性状/种群 | `h²≈0.3–0.5`、每出生 `μ≈0.01–0.05`；小种群不做可见演化承诺 |
| boids | 视觉模型 [24]；真实鸟群近邻交互偏拓扑 [25] | 2–6 只小群用全邻居/最近邻；更大群再上拓扑；视觉近似 |
| 旧随机密度 | 每区块 0–2 只（0.85 兔/0.75 鸟/0.35 狐期望） | 不采用；P2 已移除；区域目标为 4–10 兔、1–3 对鸟、0–1 狐/宏观区 |

**游戏压缩 vs 真实数量级**：1 格=1 m²、256/1024 区域、1 GEU≈100 kJ、5% 传递效率、P2 游戏校准的 0.35/day 兔周转、0–1 狐/105 ha 都是游戏校准/压缩。它们的目标是让稀疏草地可解释、可运行，不是精确复现真实草地。真实狐家域甚至可能比 1024 区域大一个数量级；这是已知近似，不应在游戏里宣称“精确生态模拟”。

**开放问题**（留给 P3/P5–P9 或 lead 决策）：

- 草/forage 的具体初始生产率和再生曲线（`g`、`G_max`）：P2 已有默认值，P5/P6 仍需验证。
- 兔周转率 `μ_R` 已用 0.35/day 作 P2 游戏校准；P5/P6 用真实出生/死亡验证，并评估是否随季节/密度变化。
- 鸟的种子/昆虫 forage 具体字段与资源量；v1 是否只做种子、昆虫作为后续。
- 小种群是否允许可见行为演化；若不允许，区域/物种级行为特征的更新规则。
- 1024 宏观狐的离线推进公式、迁移率和边界条件。
- 16 区域性能场景的具体压测方式（P2 的活跃兴趣 TTL 60 秒/最多 16 区已实现）。
- 新存档 `ecology` 的后续字段/version、旧 `creatures` 丢弃的提示/日志（P5/P8）。

## 10. 参考文献

1. Chapin, F. S., Matson, P. A., & Vitousek, P. M. (2011). *Principles of Terrestrial Ecosystem Ecology* (2nd ed.). Springer. https://doi.org/10.1007/978-1-4419-9504-9
2. Jones, C. G., Lawton, J. H., & Shachak, M. (1994). Organisms as ecosystem engineers. *Oikos*, 69(3), 373–386. https://doi.org/10.2307/3545850
3. Scurlock, J. M. O., Johnson, K., & Olson, R. J. (2002). Estimating net primary productivity from grassland biomass dynamics measurements. *Global Change Biology*, 8(8), 736–753. https://doi.org/10.1046/j.1365-2486.2002.00512.x
4. Lindeman, R. L. (1942). The trophic-dynamic aspect of ecology. *Ecology*, 23(4), 399–417. https://doi.org/10.2307/1930126
5. Wu, D., Zheng, J., Nie, S., Huang, H., Li, J., Brose, U., Chase, J. M., Fang, J., & Wang, S. (2026). Global synthesis reveals systematic variation in trophic transfer efficiency across and within ecosystems. *Science Advances*, 12(27), eaeg4002. https://doi.org/10.1126/sciadv.aeg4002
6. Brown, J. H., Gillooly, J. F., Allen, A. P., Savage, V. M., & West, G. B. (2004). Toward a metabolic theory of ecology. *Ecology*, 85(7), 1771–1789. https://doi.org/10.1890/03-9000
7. Nagy, K. A., Girard, I. A., & Brown, T. K. (1999). Energetics of free-ranging mammals, reptiles, and birds. *Annual Review of Nutrition*, 19, 247–277. https://doi.org/10.1146/annurev.nutr.19.1.247
8. Damuth, J. (1981). Population density and body size in mammals. *Nature*, 290, 699–700. https://doi.org/10.1038/290699a0
9. Marín-García, P. J., & Llobat, L. (2021). What are the keys to the adaptive success of European wild rabbit (*Oryctolagus cuniculus*) in the Iberian Peninsula? *Animals*, 11(8), 2453. https://doi.org/10.3390/ani11082453
10. Winstanley, R. K., Buttemer, W. A., & Saunders, G. (2003). Field metabolic rate and body water turnover of the red fox *Vulpes vulpes* in Australia. *Mammal Review*, 33(3–4), 295–301. https://doi.org/10.1046/j.1365-2907.2003.00015.x
11. Drakare, S., Lennon, J. J., & Hillebrand, H. (2006). The imprint of the geographical, evolutionary and ecological context on species-area relationships. *Ecology Letters*, 9(2), 215–227. https://doi.org/10.1111/j.1461-0248.2005.00848.x
12. Poulsen, J. G., Sotherton, N. W., & Aebischer, N. J. (1998). Comparative nesting and feeding ecology of skylarks *Alauda arvensis* on arable farmland in southern England with special reference to set-aside. *Journal of Applied Ecology*, 35(1), 131–147. https://doi.org/10.1046/j.1365-2664.1998.00289.x
13. Hanski, I. (1998). Metapopulation dynamics. *Nature*, 396, 41–49. https://doi.org/10.1038/23876
14. Williams, R. J., & Martinez, N. D. (2000). Simple rules yield complex food webs. *Nature*, 404, 180–183. https://doi.org/10.1038/35004572
15. Petchey, O. L., Beckerman, A. P., Riede, J. O., & Warren, P. H. (2008). Size, foraging, and food web structure. *Proceedings of the National Academy of Sciences*, 105(11), 4191–4196. https://doi.org/10.1073/pnas.0710672105
16. Olesen, J. M., Bascompte, J., Dupont, Y. L., Elberling, H., Rasmussen, C., & Jordano, P. (2011). Missing and forbidden links in mutualistic networks. *Proceedings of the Royal Society B*, 278(1706), 725–732. https://doi.org/10.1098/rspb.2010.1371
17. Charnov, E. L. (1976). Optimal foraging, the marginal value theorem. *Theoretical Population Biology*, 9(2), 129–136. <https://doi.org/10.1016/0040-5809(76)90040-X>
18. Fretwell, S. D., & Lucas, H. L. (1970). On territorial behavior and other factors influencing habitat distribution in birds. *Acta Biotheoretica*, 19, 16–36. https://doi.org/10.1007/BF01601953
19. Nathan, R., Getz, W. M., Revilla, E., Holyoak, M., Kadmon, R., Saltz, D., & Smouse, P. E. (2008). A movement ecology paradigm for unifying organismal movement research. *Proceedings of the National Academy of Sciences*, 105(49), 19052–19059. https://doi.org/10.1073/pnas.0800375105
20. Sih, A., Bell, A., & Johnson, J. C. (2004). Behavioral syndromes: an ecological and evolutionary overview. *Trends in Ecology & Evolution*, 19(7), 372–378. https://doi.org/10.1016/j.tree.2004.04.009
21. Lande, R. (1976). Natural selection and random genetic drift in phenotypic evolution. *Evolution*, 30(2), 314–334. https://doi.org/10.1111/j.1558-5646.1976.tb00911.x
22. Sekercioglu, C. H. (2006). Increasing awareness of avian ecological function. *Trends in Ecology & Evolution*, 21(8), 464–471. https://doi.org/10.1016/j.tree.2006.05.007
23. Wilson, J. D., Morris, A. J., Arroyo, B. E., Clark, S. C., & Bradbury, R. B. (1999). A review of the abundance and diversity of invertebrate and plant foods of granivorous birds in northern Europe in relation to agricultural change. *Agriculture, Ecosystems & Environment*, 75(1–2), 13–30. <https://doi.org/10.1016/S0167-8809(99)00064-X>
24. Reynolds, C. W. (1987). Flocks, herds and schools: A distributed behavioral model. *ACM SIGGRAPH Computer Graphics*, 21(4), 25–34. https://doi.org/10.1145/37402.37406
25. Ballerini, M., Cabibbo, N., Candelier, R., Cavagna, A., Cisbani, E., Giardina, I., Lecomte, V., Orlandi, A., Parisi, G., Procaccini, A., Viale, M., & Zdravkovic, V. (2008). Interaction ruling animal collective behavior depends on topological rather than metric distance: Evidence from a field study. *Proceedings of the National Academy of Sciences*, 105(4), 1232–1237. https://doi.org/10.1073/pnas.0711437105
26. Moseby, K. E., De Jong, S., Munro, N., & Pieck, A. (2005). Home range, activity and habitat use of European rabbits (*Oryctolagus cuniculus*) in arid Australia: implications for control. *Wildlife Research*, 32(4), 305–311. https://doi.org/10.1071/WR04013
27. Trewhella, W. J., Harris, S., & McAllister, F. E. (1988). Dispersal distance, home-range size and population density in the red fox (*Vulpes vulpes*): a quantitative analysis. *Journal of Applied Ecology*, 25(2), 423–434. https://doi.org/10.2307/2403834
28. Grimm, V., Revilla, E., Berger, U., Jeltsch, F., Mooij, W. M., Railsback, S. F., Thulke, H.-H., Weiner, J., Wiegand, T., & DeAngelis, D. L. (2005). Pattern-oriented modeling of agent-based complex systems: lessons from ecology. *Science*, 310(5750), 987–991. https://doi.org/10.1126/science.1116681
29. Grimm, V., Berger, U., DeAngelis, D. L., Polhill, J. G., Giske, J., & Railsback, S. F. (2010). The ODD protocol: A review and first update. *Ecological Modelling*, 221(23), 2760–2768. https://doi.org/10.1016/j.ecolmodel.2010.08.019
30. Railsback, S. F., & Grimm, V. (2019). *Agent-Based and Individual-Based Modeling: A Practical Introduction* (2nd ed.). Princeton University Press. https://www.jstor.org/stable/10.2307/jj.28274141
31. Zobel, M. (1997). The relative role of species pools in determining plant species richness: an alternative explanation of species coexistence? *Trends in Ecology & Evolution*, 12(7), 266–269. <https://doi.org/10.1016/S0169-5347(97)01096-3>
32. Hildenbrandt, H., Carere, C., & Hemelrijk, C. K. (2010). Self-organized aerial displays of thousands of starlings: a model. *Behavioral Ecology*, 21(6), 1349–1359. https://doi.org/10.1093/beheco/arq149

## 11. 证据与游戏选择的快速对照

**文献/生态学上较有支持：**

- 生产者/消费者/分解者/结构的区分；结构与生态系统工程 [1][2]。
- 能量传递效率是范围而不是 10% 定律 [4][5]。
- 草地生产量/存量不同；峰值生物量可低估 NPP [3]。
- 代谢随体重异速、兔/狐能量、家域、鸟领地 [6][7][9][10][12][26][27]。
- 食物网可用生态位/体型约束/forbidden links/物种池来生成 [11][14][15][16][31]。
- 运动、最优觅食、行为综合征、选择/漂变 [17][19][20][21]。
- 鸟的功能 guild/食性、boids/拓扑邻域 [22][23][24][25][32]。
- 集合种群、ABM/ODD/模式导向建模 [13][28][29][30]。

**合理的游戏简化：**

- 1 格=1 m²、1 GEU=1 成熟草格、1 GEU≈100 kJ；
- 局部 256、宏观 1024、0–1 狐/宏观、1–3 对鸟/局部；
- 传递效率初值 0.05、P2 游戏校准兔周转 0.35/day、狐需求 2.3 MJ/day（约 3.04 兔当量/day）；
- v1 无环食物网、v1 不做分解者/天气/季节、v1 树/灌木不作为主要食物；
- 2–6 只鸟小群、小群 boids；P2 已有宏观狐容量/投影，P8 做离线粗推进/迁移；
- 小种群不做可见个体演化承诺。

**仍属开放/需校准：**

- 草/forage 的具体初始生产率和再生曲线（P2 默认值之外）、鸟种子/昆虫资源；
- 小种群是否/如何表达行为演化；
- P4 抽样模块与区域状态的集成（P4b，进行中）；
- 1024 宏观狐的离线粗模型及迁移；
- 旧存档 `creatures` 丢弃的用户提示/迁移细节；
- 16 区域性能场景的具体压测方式；P2 的活跃兴趣 TTL 60 秒/最多 16 区、兔周转 0.35/day 已实现。

以上这些是 P3/P5–P9 的校准任务，不是 P0 文档能够替代的已实现功能。
