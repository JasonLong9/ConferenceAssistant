# SQLite 查询、分页与索引验证

实现日期：2026-11-05。原始测量报告：
[`integration_runs/sql_indexes_20261105_01.json`](../integration_runs/sql_indexes_20261105_01.json)。
本次没有打开或迁移 `.rag-data`、`.rag-real`，没有运行 ASR、LLM 或检索模型。

## 实现

`meeting_rag/sql_queries.py` 集中定义参数化 SQL、游标和新增索引；
`RagService.list_meetings`、`TaskStore.list_tasks` 执行同一组 SQL。
基准脚本直接复用这些查询，避免测量与应用分离。

| 索引 | 列顺序 | 用途 |
| --- | --- | --- |
| `meetings_visible_page` | `updated_at DESC, meeting_id DESC`，部分索引条件 `ready_version IS NOT NULL` | 有可用版本的会议列表 |
| `tasks_meeting_page` | `meeting_id, created_at DESC, task_id DESC` | 指定会议的任务列表 |
| `tasks_meeting_status_page` | `meeting_id, status, created_at DESC, task_id DESC` | 指定会议、状态的任务列表 |

已有主键和唯一索引保留。`get_task(task_id)` 继续按主键访问，不新增重复的任务 ID 索引。
Worker 领取队列的 SQL、本次未测量的其他查询未作优化声明。

构造 `RagService` / `TaskStore` 时通过 `CREATE INDEX IF NOT EXISTS` 为相应库补充索引，
兼容已有数据，并可重复执行。实际服务下次启动时才迁移其配置的数据库；
大库建索引会占用启动时间和写锁，应在维护窗口启动。本次只对临时数据库进行了迁移。

会议可见性继续使用 `ready_version IS NOT NULL`，而非仅 `status='ready'`：
新版本入库失败时，已有可查询的旧版本仍应出现在列表。

## 新增接口

```text
GET /api/agent/meetings/page?limit=50
GET /api/process/tasks?meeting_id=m1&status=queued&limit=50
```

分别返回 `{"meetings": [...], "next_cursor": ...}` 和
`{"tasks": [...], "next_cursor": ...}`。将返回的 `next_cursor` 原样作为下一次请求的
`cursor` 查询参数传入；客户端应使用标准 URL 参数编码。末页返回 `null`。

`limit` 为 1–100；任务状态可选 `queued/running/succeeded/failed`。
任务列表必须指定会议；省略状态时返回该会议所有状态。未知会议返回空任务列表。
任务列表仅投影 ID、会议、状态、阶段、进度和创建/更新时间，不返回文件路径或检查点。
原 `/api/agent/meetings` 的完整列表和 `/api/process/tasks/{task_id}` 状态接口保持兼容。
Mock 服务没有真实会议列表存储，新会议分页接口返回 503，原 Mock 接口仍可使用。

列表按时间降序并以 ID 降序打破并列，下一页使用 SQL 行值比较：
`(created_at, task_id) < (?, ?)` / `(updated_at, meeting_id) < (?, ?)`。
每次读取 `limit+1` 条判断是否还有下一页，不执行全量 COUNT，也不使用深 OFFSET。
游标含格式版本、查询范围和排序位置，校验范围、字段类型和长度；无效游标返回 422。
同一任务游标不能直接用于另一个会议或状态，但游标不是签名凭据或权限证明。

这是实时列表，不是数据库快照：新任务插入不会让后续页重复前页已有任务；
会议更新时间或任务状态在翻页期间改变，仍可能使记录跨页移动。当前没有多用户权限体系，
`meeting_id` 筛选不能充当授权检查。需要完整快照时应另外设计读取版本或快照机制。

## 可复现测量

使用已有依赖完整的 Python 环境：

```powershell
python -B scripts/benchmark_sql.py --output integration_runs/sql_indexes_new_run.json
python -B -m unittest discover -s tests/rag -v
```

脚本只创建一次性合成数据库，没有生产数据库路径参数。输出采用独占创建，不覆盖旧报告。
可调整 `--tasks`、`--meetings`、`--repeats`，默认 50000 / 10000 / 40。
如环境限制系统临时目录，请先创建可写临时目录，并在当前进程设置 `TEMP` / `TMP`。
本机实际使用 `D:\ConferenceAssistant-plus\sql_validation_tmp`。

本次实际运行：Python 3.9.12、SQLite 3.37.2、Windows、任务库 WAL。
`.venv-rag` 当前缺少 FastAPI 和 multipart，首次测试未能导入；随后改用依赖完整的
现有 Python 3.9 环境，没有安装、升级依赖。首次系统临时目录访问失败和一次无效临时路径
导致的基准失败均未生成报告，以下仅引用最终成功运行。

### 方法

- 同一份数据库先移除本次新增索引作为基线，保留既有主键/唯一索引，再创建新增索引。
- 1 万条会议中 1000 条有 ready_version；5 万条任务中一半属于热点会议，四种状态均有样本。
- 每条 SELECT 预热 3 次，重复 40 次，用 `perf_counter_ns` 计时，包含查询与结果读取。
- 保存每条 SQL、绑定参数、前后 EXPLAIN QUERY PLAN、中位数、P95、行数和结果哈希。
- 校验所有查询索引前后结果完全一致，并校验深 OFFSET 与游标返回同一页。
- 另外测量 200 次插入 + 200 次按主键更新状态的事务内批次；每轮回滚复原。
  写入测量不含提交、回滚或 fsync，不能当成持久化写入吞吐量。
- 使用热 SQLite/OS 缓存；不测 HTTP、连接创建、冷启动、并发负载或模型速度。
  测量顺序为基线在先、索引后在后；微秒级波动不能归因于索引收益。

### 本次结果（中位数，毫秒）

| 查询 | 原索引状态 | 新增索引后 |
| --- | ---: | ---: |
| 会议首屏 | 0.3926 | 0.1518 |
| 会议游标页 | 0.3925 | 0.1585 |
| 按会议任务首屏 | 11.9118 | 0.1553 |
| 按会议及状态任务首屏 | 7.0906 | 0.1505 |
| 深分页游标（对应 OFFSET 10000） | 10.0469 | 0.1711 |
| 深分页 OFFSET 10000 对照 | 24.1482 | 1.3668 |
| 按任务 ID 查状态（主键对照） | 0.0075 | 0.0378 |

任务列表从 `SCAN processing_tasks + USE TEMP B-TREE FOR ORDER BY`
变为 `SEARCH ... USING INDEX tasks_meeting_page`；状态筛选使用
`tasks_meeting_status_page`。游标页还使用复合位置范围查找。
会议首屏使用部分索引顺序扫描，游标页使用该索引范围查找；两者均不再临时排序。
任务 ID 对照前后都使用 `sqlite_autoindex_processing_tasks_1`，不宣称加速。

本次新增三个索引共耗时约 184.24 ms；任务库分配页增加约 4.19 MB，
不包含会议库、WAL 或长期碎片影响。
200 插入 + 200 状态更新批次中位数由 0.6818 ms 增至 6.3230 ms，
说明这批合成负载中存在明显的写放大，必须与读取收益一起评估。
本结果只证明这一数据分布下的查询访问路径和耗时变化，不代表真实会议数据或线上 SLA。

## 正确性与回归

最终 `python -B -m unittest discover -s tests/rag -v` 通过 79/79，
其中新增 7 项覆盖分页并列顺序、状态与会议过滤、旧 ready 版本可见性、
无效/跨范围游标、参数绑定、页间插入、已有库重复迁移、EXPLAIN 及 HTTP 兼容性。
测试使用隔离库和既有模型替身，不调用真实模型。

仓库原本存在未提交文件。本轮 `git diff --check` 指出既有
`README.md:550` 文件末尾空行；没有改动该文件修复无关差异。
新增文件和本轮修改文件另作静态与空白检查。
