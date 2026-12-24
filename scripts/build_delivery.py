"""Build and verify a deployable 8090 runtime bundle without local data or secrets."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_FILES = {
    "deploy/observability/docker-compose.observability.yml",
    "deploy/observability/prometheus.yml",
    "deploy/observability/grafana-dashboard.json",
    "deploy/observability/provisioning/datasources/prometheus.yml",
    "deploy/observability/provisioning/dashboards/conferenceassistant.yml",
    ".env.example", "README.md", "legacy/README.md", "legacy/API_DOCUMENTATION.md", "legacy/DEPLOYMENT.md",
    "requirements-rag.txt", "requirements-rag-agent.txt", "requirements-rag-audio.txt",
    "requirements-rag-databases.txt", "requirements-rag-redis.txt", "requirements-rag-reranker.txt",
    "scripts/run_agent_api.py", "scripts/run_processing_worker.py", "scripts/setup_auth_admin.py",
    "scripts/prepare_reranker_model.py", "scripts/build_delivery.py", "docs/deployment_v2.md", "docs/processing_pipeline.md",
    "docs/milvus_mysql_retrieval.md", "docs/offline_reranker.md", "docs/p0_evaluation.md",
    "docs/p1_evaluation.md", "docs/p2_evaluation.md", "docs/p2_expanded_evaluation.md",
    "docs/deployment_modes.md", "docs/benchmark_v3_evaluation.md", "docs/p2b_adaptive_rag_report.md",
    "docs/p0_resolution_quality.md", "docs/p0_release_validation.md",
    "docs/assets/meeting-detail-demo.png", "docs/acceptance_checklist.md",
}
REQUIRED = RUNTIME_FILES | {
    "meeting_rag/__init__.py", "meeting_rag/agent_api.py", "meeting_rag/processing.py",
    "deploy/mysql/compose.yaml", "deploy/milvus/compose.yaml", "deploy/milvus/embedEtcd.yaml",
    "deploy/redis/compose.yaml", "frontend/dist/index.html",
}
STATIC_SUFFIXES = {".html", ".js", ".css", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif",
                   ".ico", ".woff", ".woff2", ".ttf", ".json", ".webmanifest", ".txt", ".wasm"}
MANIFEST = "build-manifest.json"


def permitted(name):
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name:
        return False
    if name in RUNTIME_FILES:
        return True
    if any(part.startswith(".") or part == "__pycache__" for part in path.parts):
        return False
    return ((path.parts[:1] == ("meeting_rag",) and path.suffix == ".py") or
            (path.parts[:1] == ("deploy",) and path.suffix in {".yaml", ".yml"}) or
            (path.parts[:2] == ("frontend", "dist") and path.suffix.lower() in STATIC_SUFFIXES))


def file_paths(root):
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode("utf-8").split("\0")
    names = {name for name in tracked if name and permitted(name) and not name.startswith("frontend/dist/")}
    names.update(name for name in RUNTIME_FILES if (root / name).is_file())
    frontend = root / "frontend" / "dist"
    for path in frontend.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"unexpected symbolic link: {path.relative_to(root)}")
        if path.is_file():
            name = path.relative_to(root).as_posix()
            if not permitted(name):
                raise ValueError(f"unexpected frontend build file: {name}")
            names.add(name)
    missing = REQUIRED - names
    if missing:
        raise ValueError("missing required runtime files: " + ", ".join(sorted(missing)))
    for name in sorted(names):
        path = root / name
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"invalid runtime file: {name}")
        yield name, path


def sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def verify_bundle(archive):
    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
        if len(names) != len(set(names)) or MANIFEST not in names:
            raise ValueError("duplicate files or missing manifest")
        manifest = json.loads(bundle.read(MANIFEST))
        entries = manifest["files"]
        indexed = {entry["path"]: entry for entry in entries}
        if len(indexed) != len(entries) or set(names) != set(indexed) | {MANIFEST} or not REQUIRED <= set(indexed):
            raise ValueError("manifest does not match required archive files")
        for name, entry in indexed.items():
            if not permitted(name) or bundle.getinfo(name).file_size != entry["bytes"]:
                raise ValueError(f"invalid archive member: {name}")
            with bundle.open(name) as file:
                actual = hashlib.file_digest(file, "sha256").hexdigest()
            if actual != entry["sha256"]:
                raise ValueError(f"checksum mismatch: {name}")
    receipt = archive.with_suffix(archive.suffix + ".sha256")
    if receipt.is_file() and receipt.read_text(encoding="utf-8").strip() != f"{sha256(archive)}  {archive.name}":
        raise ValueError("archive checksum mismatch")
    return manifest


def build_bundle(root, output, revision):
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", revision):
        raise ValueError("invalid revision label")
    files = list(file_paths(root))
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"conferenceassistant-runtime-{revision[:12]}.zip"
    temporary = archive.with_suffix(".zip.tmp")
    manifest = {"revision": revision, "files": []}
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for name, path in files:
                content = path.read_bytes()
                bundle.writestr(name, content)
                manifest["files"].append({"path": name, "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()})
            bundle.writestr(MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False))
        verify_bundle(temporary)
        os.replace(temporary, archive)
    finally:
        temporary.unlink(missing_ok=True)
    receipt = archive.with_suffix(".zip.sha256")
    receipt_tmp = receipt.with_suffix(".sha256.tmp")
    receipt_tmp.write_text(f"{sha256(archive)}  {archive.name}\n", encoding="utf-8")
    os.replace(receipt_tmp, receipt)
    verify_bundle(archive)
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "delivery")
    parser.add_argument("--revision")
    parser.add_argument("--verify", type=Path)
    args = parser.parse_args()
    if args.verify:
        manifest = verify_bundle(args.verify)
        print(f"Verified {len(manifest['files'])} runtime files at {manifest['revision']}")
        return
    revision = args.revision or subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    archive = build_bundle(ROOT, args.output, revision)
    print(f"Verified runtime bundle: {archive}")


if __name__ == "__main__":
    main()
