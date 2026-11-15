# DeepSeek and Milvus Standalone smoke test

Date: 2026-11-13 (Asia/Shanghai)

The installed project script `scripts/verify_rag_api.py` passed with `--real-model` and `--milvus-uri http://127.0.0.1:19530`.

- Synthetic UTF-8 text was uploaded through the FastAPI endpoint.
- MySQL 8.0.26 persisted the task. The worker processed it and the background indexer published it to Milvus Standalone 2.6.4.
- BGE embeddings, BM25/RRF and the local ONNX reranker supplied evidence to the configured DeepSeek API.
- The release question returned the expected Friday answer with a citation tied to the synthetic meeting.
- The budget question returned abstained because the synthetic text had no budget evidence.

This run used synthetic text. It did not measure live model quality on the development set or exercise audio transcription.

