# Redis 缓存联调记录

2026-11-06 在 Windows 上使用 Redis 8.6.7、redis-py 5.2.1、Python 3.12.8、Chroma 1.5.5 和 SQLite 3.45.3 完成联调。脚本调用实际的 `RagService.search`、Chroma 和 Redis，仅在向量搜索入口增加调用计数。测试语料为两场合成会议，向量由项目的离线哈希嵌入生成。

## 实测结果

| 检查 | 观测结果 |
| --- | --- |
| 缓存命中 | 同一查询返回相同证据，第二次跳过向量搜索。Redis 值为 chunk ID 和距离，首次观测 TTL 为 60 秒。 |
| 版本替换 | 更新纪要后相同问题返回新内容并写入新键。旧键仍存在，等待 TTL 回收。 |
| 会议范围 | 不同授权会议集合只返回对应会议，切回原集合时命中其缓存。删除会议后，全局检索不再返回已删除资料。 |
| TTL 到期 | 用 1 秒 TTL 写入测试键，观察到 Redis 自行过期，之后同一查询重新检索。 |
| 断连与恢复 | 实际停止 Redis 后，两次检索均返回预期证据并调用向量搜索。重启 Redis 并等待退避结束后，第一次检索重建缓存，第二次命中。 |

分别用相同的 40 条查询测量首次查询和重复查询。计时覆盖本地 `RagService.search`，连接已预热。

| 路径 | 中位数 | 平均耗时 | 向量查询次数 |
| --- | ---: | ---: | ---: |
| Redis 未命中 | 3.571 ms | 3.739 ms | 40 |
| Redis 命中 | 0.604 ms | 0.673 ms | 0 |

完整计时样本与检查结果见 [JSON 记录](../integration_runs/redis_cache_20261106_01.json)。另运行了 6 项缓存单元测试，全部通过。上述耗时来自本地环回与小型合成语料。覆盖范围为检索服务层，HTTP 请求、LLM 和线上负载未计入。授权范围由脚本直接传给服务层，HTTP 用户认证与授权映射仍需另行接入。

## 复现

在已安装项目 RAG 依赖的 Python 3.12 环境中安装 `redis==5.2.1`。准备本机可执行的 `redis-server`。本次采用 [Redis 8.6.7 的 Windows MSYS2 移植版](https://github.com/redis-windows/redis-windows/releases/tag/8.6.7)，压缩包 SHA-256 为 `08286eb017217fb18af0e70454099133ae24e3a90d9d837f67d93286f7f441d0`。

在项目根目录运行，替换示例中的可执行文件路径，并为每次运行指定一个新的报告文件名。

```powershell
.\.venv-rag\Scripts\python.exe -m pip install redis==5.2.1
.\.venv-rag\Scripts\python.exe -B scripts/verify_redis_cache.py --redis-server 'D:\path\to\redis-server.exe' --output integration_runs/redis_cache_replay.json
python -B -m unittest discover -s tests/rag -p test_search_cache.py -v
```

脚本在随机环回端口启动带临时密码的独立 Redis 进程，禁用 Redis 持久化，在项目 `.tmp` 下创建隔离数据，并在退出时停止它启动的进程。输出文件采用独占创建。若 Windows 沙箱阻止 MSYS2 创建命名对象，可从本机 PowerShell 运行上述命令。本次在受限沙箱内遇到这一启动错误，允许本机进程执行后完成联调。
