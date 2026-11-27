# 存法迁移：从 JSON 单表到拆分明细

## 背景

旧存法把一份菜单档案的全部输入（菜单行、菜品与半成品配方、采购原料、投料关系）
整体存进 `business_cases.payload` 一个 JSON。新存法把它们拆到规范化明细表：

| 新表 | 存放内容 | 唯一约束（幂等关键） |
| --- | --- | --- |
| `menu_archives` | 档案头（批次名） | 每个 `case_id` 一行 |
| `menu_lines` | 菜单行 | `(case_id, line_code)` |
| `recipe_cards` | 菜品与半成品配方 | `(case_id, recipe_code)` |
| `ingredient_cards` | 采购原料（库存、包装量按文本存精确十进制） | `(case_id, ingredient_code)` |
| `recipe_components` | 投料关系（父配方 → 子项，单位耗用量） | `(case_id, parent_code, component_code)` |
| `app_settings` | 存法模式等开关 | 按 `setting_key` 唯一 |

旧表 `business_cases` 在整个迁移期间保留不删，是回退与双存核对的依据。
表结构由 `src/models/tables.py` 定义，应用启动时 `schema.create_all` 自动建新表；
同时 `src/models/upgrade.py` 用 inspector 检查并给旧实例已存在的 `business_runs`
幂等补 `input_snapshot`、`input_source` 两列（create_all 不会给已存在的表加列）。
因此持久化卷上的旧版本直接用新镜像启动即可完成结构升级，无需手写 DDL；
重复启动不会重复加列。

## 三态状态机

模式保存在 `app_settings` 的 `storage_mode`，未配置时默认 `legacy`，升级前后行为不变。

```
legacy ──进入双写──▶ dual ──核对一致、停用旧数据──▶ new
  ▲                  │                            │
  └────退回旧存法─────┴──────────退回旧存法────────┘
```

- `legacy`：录档只写旧 JSON；队列与页面行为与迁移前完全一致。
- `dual`：录档**双写**旧 JSON 与拆分明细。历史档案用回填脚本补齐明细，
  然后用同一展算引擎跑两种输入，核对配方路径与建议包数。
- `new`：停用旧数据。录档写拆分明细，入队快照从拆分明细重构，
  查档页面与备料单不受影响。旧表保留，随时可退回 `legacy`。

非法跳转（如 `legacy` 直接到 `new`）会被状态机拒绝，确保停用旧数据前
一定经过双写回填与核对。

## 队列输入快照

`business_runs` 新增 `input_snapshot`、`input_source` 两列。入队时把当时的
展算输入固化到任务行上：

- `dual` 及以前入队：快照取自提交时的旧 JSON，`input_source=legacy`。
- `new` 下入队：快照由拆分明细重构，`input_source=new`。
- 迁移前已排队、没有快照列的历史任务：领取时回退读旧 JSON。

因此切换前排队的任务按提交时输入展算；即使入队后才停用旧数据，
worker 领取时仍用快照，不会读到迁移后的口径。

## 操作步骤（容器内）

```sh
# 0. 查看当前模式与覆盖率
docker compose exec backend python -m scripts.migrate_storage status

# 1. 复核员进入双写（也可在前端“存法迁移”页操作）
docker compose exec backend python -m scripts.migrate_storage switch dual

# 2. 经办员幂等回填历史档案；中断后直接重跑，已入库档案自动跳过
docker compose exec backend python -m scripts.migrate_storage backfill

# 3. 全量核对两种存法的配方路径与建议包数，存在差异时退出码为 1
docker compose exec backend python -m scripts.migrate_storage verify

# 4. 核对全部一致后停用旧数据
docker compose exec backend python -m scripts.migrate_storage switch new

# 任一步试切换失败：退回旧存法，试用期间录的新档因双写保留了旧 JSON，
# 按原编号仍可查到、可展算
docker compose exec backend python -m scripts.migrate_storage switch legacy
```

前端“存法迁移”页提供同样的三步操作，权限与 API 一致：

| 接口 | 方法 | 角色 | 作用 |
| --- | --- | --- | --- |
| `/storage/status` | GET | 登录即可 | 当前模式与回填覆盖率 |
| `/storage/backfill` | POST | 经办员 | 幂等回填 |
| `/storage/verify` | POST | 复核员 | 双存路径与包数核对 |
| `/storage/mode` | POST | 复核员 | 模式切换（状态机校验） |

## 幂等与中断恢复

- 回填以**档案**为粒度，每个档案一个独立事务提交。进程崩溃只回滚当前档案，
  已提交的不受影响，重跑从断点继续。
- 每张明细表对 `(case_id, 业务编号)` 建唯一约束；即便两个回填进程并发，
  重复写入也会被数据库拒绝并按“已跳过”处理，同一档案不会重复入库。
- 双写期重复提交同一档案、回填重跑，都先查 `menu_archives` 是否已存在，
  存在即跳过。

## 核对口径

`services/storage.py` 对两份展算报告抽取两组签名逐项比对：

- 配方路径：菜单行、原料编号、完整配方路径、连乘算式、路径用量、采购口径。
- 建议包数：原料编号、需求量、缺口、建议包数、建议采购量。

任一组不一致则该档案核对不通过，`verify` 报告差异类型与样例，
此时保持 `dual` 修正，不允许带差异停用旧数据。

## 回退方案

`new → legacy` 只改 `app_settings` 中的模式，不删任何数据。回退后：

- 查档、录档、出备料单恢复走旧 JSON；
- 双写期与 `new` 期录的档案在 `business_cases` 中都有对应旧 JSON 行，
  按原编号可查、可展算；
- 已排队任务继续用各自的入队快照，不受模式回退影响。
