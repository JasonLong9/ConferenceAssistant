# 早期音频服务（8080）

早期的独立音频处理与接口实验集中在此目录，保留原有 Python 模块间的导入关系、历史文档及第三方 pyannote 源码和许可证。现行会议知识管理应用使用仓库根目录的 `meeting_rag/` 和 `scripts/`，请参阅 [部署指南](../docs/deployment_v2.md)。

如需运行旧版，进入此目录，并将上级目录加入 Python 模块路径，以便历史代码导入共享模块。

```powershell
Set-Location legacy
$env:PYTHONPATH = (Resolve-Path ..).Path
python -m pip install -r requirements.txt
python -m uvicorn web_service:app --host 127.0.0.1 --port 8080
```

旧版依赖、模型及可选声纹组件需要按 [历史部署文档](DEPLOYMENT.md) 准备。从本目录运行 `docker compose --env-file ../.env up --build`，使用项目根目录现有配置、模型及输出目录。旧版测试脚本需要自行准备有权使用的测试音频，运行结果应留在本地。依据新旧服务入口选择对应说明。
