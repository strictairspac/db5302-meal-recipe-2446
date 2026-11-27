# 砚街食堂·团餐备料展开

MySQL 递归 CTE 展开多层配方，汇总共享原料并识别循环。面向演示数据和本地复现，场景、操作剧本和业务边界见 [BUSINESS.md](BUSINESS.md)。

## 业务模块

- 菜单批次
- 半成品配方
- 原料展算
- 采购备料单
- 存法迁移（JSON 单表 → 菜单/配方/投料/原料拆分明细，支持双写核对、幂等回填与回退）

## 本地运行

```sh
cp -n .env.example .env
docker compose up -d --build --wait
```

- 工作台 `http://127.0.0.1:18291`
- FastAPI 文档 `http://127.0.0.1:19291/docs`
- MySQL 8.0 端口 `127.0.0.1:17791`，账号 `app`，演示库 `workflow`
- `docker compose exec -T backend python -m scripts.seed_demo` 手动重跑演示数据
- `docker compose logs -f backend worker` 查看运行情况
- `docker compose down` 停容器并保留演示卷

### 存法迁移

档案输入从 `business_cases.payload` 单个 JSON 迁到菜单行、配方、原料、投料关系四张明细表，按 `legacy → dual → new` 三态推进，任一步可退回旧存法。入队时固化输入快照，停用旧数据后排队任务仍按提交时输入展算；回填按档案独立事务、靠唯一约束幂等，中断重跑不重复入库；切换前用同一展算引擎核对两种存法的配方路径与建议包数。完整步骤见 [backend/migrations/STORAGE_MIGRATION.md](backend/migrations/STORAGE_MIGRATION.md)，前端“存法迁移”页或 `python -m scripts.migrate_storage` 均可操作。

### 本地测试

测试用 SQLite 内存库与纯 Python 展算替身，不依赖 MySQL/Redis：

```sh
cd backend
python tests/test_migration.py       # 拆分明细、幂等回填、快照、回退、核对口径
python tests/test_migration_api.py   # 路由权限与三态迁移全流程
```

### 演示账号

统一密码 `Demo-Walkthrough-2026`。

| 账号 | 角色 | 能执行的操作 |
|---|---|---|
| `operator` | 经办员 | 读取档案、创建实验输入、提交执行、导出结果 |
| `reviewer` | 复核员 | 读取、导出和签署结果 |
| `viewer` | 观察员 | 读取、导出已有结果 |

`SEED_DEMO=true` 启动时生成账号与一个业务样例。工作台新建档案会预填样例。可编辑表单中的数值、文本和结构化 JSON 后提交。业务说明中的原始文件是上游示例，演示数据通过表单录入。角色枚举位于后端 `src/constants/workflow.py` 与前端 `src/constants/workflow.js`。执行状态枚举也位于这两个文件，使用于队列、列表和执行详情。证据校验码是报告 JSON 按 UTF-8、键排序且省略多余空格序列化后的 SHA-256。

## 工程结构

| 服务 | 实现 |
|---|---|
| frontend | Nginx 与原生 HTML、CSS、JavaScript |
| backend | Python 3.11、FastAPI、SQLAlchemy |
| worker | Python 持久队列执行与 Redis 唤醒信号 |
| db | MySQL 8.0，持久卷保存档案、执行、证据及审计 |
| redis | Redis 7，追加日志卷保存队列唤醒信号 |

编辑 `backend/src/services/domain.py` 可修改试算方法与业务表单说明。API 路由、数据定义和页面位于 `backend/src/routes/`、`backend/src/models/` 与 `frontend/src/pages/`。开发时更新源文件后重新构建对应服务。

`.env.example` 提供 `FRONTEND_PORT`、`BACKEND_PORT`、`DB_PORT`、`DB_PASSWORD`、`AUTH_KEY` 、`SEED_DEMO` 与 `NETWORK_SUBNET`。修改 `NETWORK_SUBNET` 可避开本机现有容器网段。所有发布的端口绑定本机回环地址。接入独立部署前需配置自己的凭据并按业务范围做独立验收。

[MIT License](LICENSE)
