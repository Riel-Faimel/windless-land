# 结构后层（structures）

这个包是 Windless Land 的独立 **结构（ruin / structure block）** 后置层，不并入地形生成模块或 `TerrainRegistry`：**地形生成先按原样完成，之后结构层才运行**。结构模块不能修改 terrain，也不参与地形候选、权重或仲裁；它们只读取已经生成完成的区块和纯字段样本，然后放置由 `StructureBlock` 组成的残垣。结构层本身不写 `Chunk.tiles`；结构物化后、实体生成前，`World` 只把结构格上的花丛状态清成无花草地并移除对应的 `_flower_regrowth` 计时器（格状态更新，不改地形生成、规则或布局）。这里没有 instances、dungeon、任务、NPC 或新的地表美术系统。

## 生成顺序（World 集成）

`World._populate_chunk(cx, cy)` 的顺序固定：

1. `ChunkManager.ensure_chunk` 生成或读取地形区块（地形生成逻辑完全未改）。
2. 结构层 `StructureManager.populate_chunk(chunk, actor_cells)` 运行：按注册顺序逐模块做确定性区块概率 roll，调用 `generate(ctx)`，校验后把 `StructureBlock` 写入独立缓存。
3. `World._clear_flowers_under_structures` 清理本区块的结构格：grass variant 2（有花草地）换成既有的无花 variant 1，并删除该格的 `_flower_regrowth` 待再生条目。它每次 pop 都幂等执行（包括读档后结构已存在的区块），之后把更新后的 chunk 传下去。
4. 实体层 `EntityManager.populate_chunk` 运行，`occupied = actor_cells ∪ 本区块全部结构格`，所以树、碎石、木桩、树莓丛都不会长到结构块上。

`StructureManager` 只把结构格当作阻挡/装饰数据；它不会写 `Chunk.tiles`。地块状态的唯一例外是 `World` 在结构物化后、实体生成前清除结构格上的花丛变体和待再生计时器（非结构格不受影响，无花草地复用 variant 1）。地形、实体、生态的 registry 和 spec 里没有结构分支。

## 模块文件

| 文件 | 内容 |
|---|---|
| `specs.py` | `StructureBlockSpec`、`StructureSpec`、`BlockPlacement`、`StructureModule` Protocol、key/数值校验 |
| `palette.py` | 默认小调色板：`wall`（残墙，3 变体，阻挡）、`pillar`（石柱，2 变体，阻挡）、`floor`（石板，4 变体，可走）、`rubble`（碎石，4 变体，可走） |
| `context.py` | 每个区块只读的 `StructureContext` |
| `registry.py` | `StructureRegistry`、`DEFAULT_STRUCTURE_MODULES`、`DEFAULT_STRUCTURE_REGISTRY` |
| `manager.py` | `StructureBlock`、`StructureManager`、`structure_chunk_roll` |
| `modules/ruined_foundation.py` | 第一个具体模块：`ruined_foundation` / 荒原残垣 |

## 协议

```python
spec = StructureSpec(
    key="ruined_foundation",            # 小写 ASCII 标识，注册表内唯一
    name="荒原残垣",
    seed_label="structures/v1/ruined_foundation",  # SeedTree 标签前缀
    chance=0.06,                        # 每区块出现概率 [0, 1]
    block_kinds=("wall", "pillar", "floor", "rubble"),  # 允许引用的块类型
)

class MyStructure:
    spec = spec
    def generate(self, ctx: StructureContext) -> Sequence[BlockPlacement]:
        ...
```

`StructureModule.generate(ctx)` 必须纯粹且确定：只使用 `ctx.unit(label, x, y)`（由 `SeedTree` 派生，不用全局 RNG）和只读的 terrain/field 查询；允许返回空结果（例如此地块临水太多）。返回的 placement 用绝对世界坐标 `BlockPlacement(kind, x, y, variant)`，也可以用 `ctx.place(kind, local_x, local_y, variant)` 从 chunk-local 坐标构造。

`StructureRegistry` 校验：模块有正确的 `StructureSpec` 和可调用的 `generate`；模块 key 唯一；块 key 唯一；`spec.block_kinds` 引用的每个块都在调色板中存在。它不解析 terrain registry 内部，也不认识地形模块。`StructureSpec` 校验还要求 `block_kinds` 非空且不重复。

## StructureContext（只读、chunk-local）

- `chunk` / `chunk_x` / `chunk_y` / `origin_x` / `origin_y` / `size`（16）
- `world_x(local_x)`、`world_y(local_y)`、`world_cell(local_x, local_y)`：chunk-local 到世界坐标转换（越界抛 `ValueError`）
- `terrain_key(local_x, local_y)`：从当前最终地形区块解析出的地形 key（`grass`、`wetland` 等）
- `field_sample(local_x, local_y)`：以世界坐标调用 `WorldModel.sample` 的纯字段样本（可为空，未配置 sampler 时抛 `ValueError`）
- `occupied` / `is_occupied(local_x, local_y)`：**chunk-local** 的占用格集合，包括已放置的 actor 格和此前模块（按注册顺序）已经放置的结构格
- `unit(label, x, y, *parts)`：`SeedTree.unit` 的确定值
- `cells()`、`in_bounds(local_x, local_y)`、`place(kind, local_x, local_y, variant=0)`

上下文不提供写接口，也不允许查询其他区块的最终地形；结构模块因此只能看到当前 16×16 区块的已定地形和纯字段。

## StructureManager

`StructureManager(seed_tree, registry=None, *, terrain_key_for_code=None, field_sampler=None, state=None)`。`World` 会传入自己的 `SeedTree`、地形 key 解码函数、字段样本函数和注入的 `structure_registry`。管理器本身不持锁、不记 revision；这些和实体层一样由 `World` 在 `self._lock` 内负责。

- 每个 chunk 的每个模块只掷一次：`structure_chunk_roll(seed_tree, spec, cx, cy) == seed_tree.unit(spec.seed_label + "/chunk", cx, cy)`；`roll < spec.chance` 才调用 `generate`。
- 校验返回的每个 placement：必须是 `BlockPlacement`；在当前 chunk 边界内；不重复；kind 在全局调色板中且属于该模块的 `spec.block_kinds`；variant 在块 spec 的 `0..variants-1` 内；不与 `occupied`（actor 格或之前模块的格子）重叠。**所有校验通过前不会写入任何块**；不合法时整次 pop 抛错且 chunk 不会被标记 populated。
- `populate_chunk(chunk, occupied=()) -> bool`：第一次处理该 chunk 返回 `True`（即使模块返回空或全部被 chance 跳过，chunk 仍被标记 populated，不再重掷或重生成）；之后返回 `False`。
- 缓存 `_by_cell: (x, y) -> StructureBlock`，并按 chunk 建索引；`blocks`（按 `(y, x)` 排序的 tuple）、`at`、`structures_at`、`blocking_at`、`blocks_in_rect`（闭区间）、`cells_in_chunk`、`blocking_cells`、`populated_chunks`、`is_populated`、`registry`。
- `StructureBlock(kind, x, y, variant)` 带只读 `spec` 和 `blocking`；`to_dict()` **恰好**是 `{"kind", "x", "y", "variant"}`。

### 持久化（SAVE_FORMAT 7）

顶层必需键 `structures`：

```text
{
  "version": 1,
  "populatedChunks": ["cx,cy", ...],              # 排序后的 "cx,cy" 字符串
  "blocks": [{"kind": "...", "x": 0, "y": 0, "variant": 0}, ...]
}
```

读档严格校验 `version == 1`、chunk key、block 字段（缺失、额外字段、未知 kind、越界 variant、重复格、非整数坐标都报错）。`populatedChunks` 决定哪些 chunk 已经处理过；读档后已保存的 chunk 绝不重新掷骰或重新生成，已有结构原样保留（区块再次进入 `_populate_chunk` 时仍会幂等清除结构格上残留的花丛状态）。读档时块所在的 chunk 也会并入 populated 集合。`SAVE_FORMAT=7` 不兼容 format 6，没有旧字段迁移。

## 第一个模块：荒原残垣（`ruined_foundation`）

- 形状：9×7 的残破石基，生成时按 `SeedTree` 做 4 种朝向（原向、镜像、转置、转置+镜像）并在区块内随机落点。
- 可读的“围合 + 柱廊”：一侧是**始终完整**的 9 格柱廊背墙（5 个 pillar + 4 段 wall，全部阻挡）；其余墙段按确定性 decay 保留，缺掉的位置可能变成可走 rubble 或留空；正面中央 3 格是门洞。
- 内部：中心和门洞通道的 12 格核心 floor **始终存在**（可走石板）；其余内部地面按 decay 变成 floor / rubble / 空地；外墙外还有稀疏的 loose rubble。只使用 `wall/pillar/floor/rubble` 四种结构块，不生成 entity。
- 地形：只用当前最终地形的 `terrain_key` 白名单 `("grass", "wetland")`（草地与湿地，均为可走陆地）；水、河流、未知/阻挡地形一律跳过该格。至少需要 14 个块、1 个阻挡块、6 个 floor 才返回结果，避免水边只落几块碎块。
- 占用：`ctx.is_occupied` 的格子直接留洞（不改变其他格子的确定性结果）；actor 不会被墙/柱盖住。区块内全部地形都不是允许地形时返回空。
- 频率：`RUINED_FOUNDATION_CHANCE = 0.06`（平均约 17 个区块 1 处；`performance` 种子的 64 块窗口实测 4 处，`demo` 6 处）。调这个常量即可整体调稀/调密；`RUINED_FOUNDATION_SPEC` 的 chance 来自它，测试或演示可 `replace(RUINED_FOUNDATION_SPEC, chance=1.0)` 注入 `RuinedFoundationModule(spec)`。
- 其他可调常量在模块顶部：`RUIN_WIDTH/HEIGHT`（形状常量）、`RUIN_WALL_KEEP`、`RUIN_FLOOR_KEEP`、`RUIN_WALL_RUBBLE`、`RUIN_FLOOR_RUBBLE`、`RUIN_OUTER_RUBBLE`、`RUIN_MIN_BLOCKS`、`RUIN_MIN_FLOOR_BLOCKS`。

## World 接入与快照

- `World(structure_registry=..., structures=state)`（构造器）以及 `World.create/open_or_create/load(..., structure_registry=None)`；只读属性 `world.structure_manager`、`world.structure_registry`、`world.structures`（`tuple[StructureBlock, ...]`，按 `(y, x)` 排序）。`world.ensure_rect` / view / observe / 移动探测会惰性 pop 新区块；结构层新 pop 区块和地形/实体一样会递增 revision、标记 dirty 并在 `ensure_rect` 时保存（`save=False` 的只读 helper 不立刻写盘）。
- `world.structures_at(x, y)`、`world.blocking_structure_at(x, y)` 会像实体 helper 一样先确保该区块已 pop（`save=False`）。
- 阻挡：`_probe_surface`（actor 移动/生成）和 `_probe_creature_surface`（地面生物）都在已生成区块上把 blocking 结构块和地形/实体一起检查；未生成区块仍只用高程陆地代理（tick 不会为结构额外生成区块）。可走的 floor/rubble 不阻挡。
- `view_snapshot` 与 `observation_snapshot` 顶层新增 `structures: [{kind, x, y, variant}, ...]`，按 `(y, x)` 排序，只含对应矩形内（view 是视野、observation 是 area）的块；observation 没有中心角色时为空列表。`world_snapshot` **不加** `structures`。`view.walkable` 仍只表示地形可走性（与实体阻挡的现有约定一致）；客户端用 `structures` 和调色板自行绘制。API 版本保持 v5（这是 additive 字段）。

## 限制（第一版）

- **严格 chunk-local（16×16）**：模块只处理自己的区块，不能跨区块延续墙体或建筑；跨区块结构（需要多 chunk 预约/写入协调）尚未实现。管理器会拒绝任何越界 placement。
- 结构只在区块首次 pop 时生成一次并随存档保存；没有运行时生成、拆除或重建。区块已经 pop 后才站到其上的 actor 只可能站在可走结构格上（墙/柱在 `_probe_surface` 中已被阻挡）。
- 一种模块只实例化一次（默认注册表只有 `ruined_foundation`）；每次 pop 每模块最多一处结构。不支持同一区块放多个同类模块（可注册多个 key 并共享布局参数）。
- `field_sample` 是给后续模块留的只读入口；荒原残垣目前只使用地形 key 与 occupancy。
- 客户端/UI 已按 `structures` payload 绘制结构方块并在地图显示；`world_snapshot` 不包含结构。
