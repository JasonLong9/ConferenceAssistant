"""Run the optional Stage Four A Agent API with initialized production resources."""
import argparse
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn
from meeting_rag.runtime_config import PROVIDERS
from meeting_rag.agent_api import create_agent_app
from meeting_rag.mock_demo import create_mock_app
from meeting_rag.processing import TaskStore
from meeting_rag.search_cache import RedisSearchCache


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--mock', action='store_true', help='run offline mock demo; no model or production data')
    parser.add_argument('--lite', action='store_true', help='local text knowledge base; optional model API')
    parser.add_argument('--data-dir', default='.rag-real')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8090)
    parser.add_argument('--processing-db')
    parser.add_argument('--processing-storage')
    parser.add_argument('--model-mode', choices=('public', 'private', *PROVIDERS))
    parser.add_argument('--model-url')
    parser.add_argument('--retrieval', choices=('vector', 'bm25', 'hybrid', 'rerank', 'adaptive'))
    parser.add_argument('--reranker-model', help='local ONNX reranker directory; required for rerank mode')
    parser.add_argument('--milvus-uri', help='optional Milvus endpoint')
    parser.add_argument('--milvus-namespace', help='stable collection namespace for this data directory')
    args = parser.parse_args()
    if args.mock and args.lite:
        parser.error("choose either --mock or --lite")
    directory = ".conferenceassistant-demo" if args.mock else ".conferenceassistant"
    args.processing_db = args.processing_db or directory + "/processing.sqlite3"
    args.processing_storage = args.processing_storage or directory + "/storage"
    frontend = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    frontend = frontend if (frontend / "index.html").is_file() else None
    if args.mock:
        app = create_mock_app(processing_store=TaskStore(args.processing_db, args.processing_storage),
                              frontend_dir=frontend)
        uvicorn.run(app, host=args.host, port=args.port)
        return
    if args.lite:
        from meeting_rag.lite import create_lite_app
        app, service = create_lite_app(
            TaskStore(args.processing_db, args.processing_storage), frontend,
            args.model_mode or os.getenv("CONFERENCE_MODEL_MODE", "mock"), args.model_url,
        )
        try:
            uvicorn.run(app, host=args.host, port=args.port)
        finally:
            service.close()
        return
    from dotenv import load_dotenv
    from meeting_rag.real_agent import ChatClient, open_production_service
    load_dotenv(Path('.env'), override=False)
    args.milvus_uri = args.milvus_uri or os.getenv('CONFERENCE_MILVUS_URI')
    args.milvus_namespace = args.milvus_namespace or os.getenv('CONFERENCE_MILVUS_NAMESPACE')
    args.reranker_model = args.reranker_model or os.getenv('CONFERENCE_RERANKER_MODEL')
    retrieval = args.retrieval or os.getenv('CONFERENCE_RETRIEVAL_MODE') or ('adaptive' if args.reranker_model else 'hybrid')
    if retrieval not in ('vector', 'bm25', 'hybrid', 'rerank', 'adaptive'):
        parser.error('invalid CONFERENCE_RETRIEVAL_MODE')
    if retrieval == 'rerank' and not args.reranker_model:
        parser.error('--retrieval rerank requires --reranker-model')
    if args.milvus_uri and not args.milvus_namespace:
        parser.error('--milvus-uri requires --milvus-namespace')
    mysql_dsn = os.getenv('CONFERENCE_MYSQL_DSN')
    if not mysql_dsn or not args.milvus_uri:
        parser.error('set CONFERENCE_MYSQL_DSN and --milvus-uri for the real API')
    jwt_secret = os.getenv('CONFERENCE_JWT_SECRET')
    auth = None
    if jwt_secret:
        from meeting_rag.auth import AuthStore
        auth = AuthStore(mysql_dsn, jwt_secret)
    tokens_file = None if auth else os.getenv('CONFERENCE_ACCESS_TOKENS_FILE')
    access_tokens = None
    if tokens_file:
        access_tokens = json.loads(Path(tokens_file).read_text(encoding="utf-8"))
        if (not isinstance(access_tokens, dict) or not access_tokens or
                any(not token.strip() or (scope is not None and (
                    not isinstance(scope, list) or
                    any(not isinstance(item, str) or not item.strip() for item in scope)
                )) for token, scope in access_tokens.items())):
            parser.error('token file must map bearer tokens to null (admin) or a list of meeting IDs')
    if not auth and not access_tokens and args.host not in ('127.0.0.1', 'localhost', '::1'):
        parser.error('configure authentication before binding to a non-loopback host')
    from meeting_rag.reranker import OnnxReranker
    default_threads = min(4, os.cpu_count() or 2)
    reranker = (OnnxReranker(args.reranker_model, threads=int(os.getenv('CONFERENCE_RERANKER_THREADS', str(default_threads))))
                if retrieval in ('rerank', 'adaptive') and args.reranker_model else None)
    redis_url = os.getenv('CONFERENCE_REDIS_URL', '').strip()
    with ExitStack() as cleanup:
        cache = None
        if redis_url:
            cache = RedisSearchCache.from_url(
                redis_url, ttl_seconds=int(os.getenv('CONFERENCE_REDIS_TTL_SECONDS', '300')),
            )
            cleanup.callback(cache.close)
        service = open_production_service(
            args.data_dir, search_cache=cache, retrieval=retrieval, reranker=reranker,
            milvus_uri=args.milvus_uri, milvus_namespace=args.milvus_namespace,
            milvus_token=os.getenv('CONFERENCE_MILVUS_TOKEN'), mysql_dsn=mysql_dsn,
        )
        cleanup.callback(service.close)
        client = ChatClient(mode=args.model_mode, endpoint=args.model_url)
        print("Meeting model:", client.model)
        store = TaskStore(args.processing_db, args.processing_storage,
                          mysql_dsn=mysql_dsn)
        frontend = Path(__file__).resolve().parents[1] / "frontend" / "dist"
        app = create_agent_app(service, client, processing_store=store, access_tokens=access_tokens, auth=auth,
                               frontend_dir=frontend if (frontend / "index.html").is_file() else None)
        uvicorn.run(app, host=args.host, port=args.port)


if __name__ == '__main__':
    main()
