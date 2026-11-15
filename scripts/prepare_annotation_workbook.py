"""Render frozen chunks verbatim as an escaped HTML human review worksheet."""
import argparse
import html
import json
from pathlib import Path

from evaluation.schema import EXPECTED_CORPUS, load_corpus


def render_workbook(manifest, chunks):
    esc = lambda value: html.escape(str(value), quote=True)
    parts = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>人工标注工作表</title>',
        '<style>body{max-width:1100px;margin:32px auto;font:16px/1.6 sans-serif;padding:16px}pre{white-space:pre-wrap;overflow-wrap:anywhere;border:1px solid #bbb;padding:16px}code{overflow-wrap:anywhere}article{border-top:2px solid #888;margin-top:32px}textarea{width:95%;min-height:80px}</style>',
        '<h1>阶段二 B：人工标注工作表（未标注）</h1>',
        '<p>语料指纹：<code>'+esc(manifest['corpus_fingerprint'])+'</code></p>',
        '<p>3 个会议 ID、9 个 chunk；两份纪要主题相近，独立会议来源未核实；真实转录只有 60 秒，有 Unknown 发言人。纪要无说话人和精确时间。不得据此虚构身份或时间。</p>',
        '<p>全局问题必须读完全部 9 条；指定会议问题必须读完该会议全部资料。列出所有相关 chunk，可多选。无答案需通读当前范围并说明缺少什么，不能凭一次检索未命中判断。相似证据应分别审查，不能只标首条。</p>',
        '<p>本页笔记框仅供阅读时临时记录，刷新或关闭不会保存，也不会生成标签。请将人工结果填写到独立 JSONL，按说明运行校验。没有预填问题或 ground truth。</p>']
    for i, chunk in enumerate(chunks, 1):
        parts.append(f'<article id="chunk-{i}"><h2>Chunk {i}</h2><dl>')
        for key in ('chunk_id','meeting_id','meeting_name','source_type','speaker_id','start_time','end_time','chunk_index','source_version'):
            parts.append('<dt>'+key+'</dt><dd><code>'+esc('null' if chunk[key] is None else chunk[key])+'</code></dd>')
        parts.append('</dl><h3>完整原文（未截断、未改写）</h3><pre data-chunk-id="'+esc(chunk['chunk_id'])+'">'+esc(chunk['content'])+'</pre>')
        parts.append('<label>人工笔记（暂存，不自动保存）<textarea placeholder="相关事实、歧义、相似内容、证据缺失；不代表已审查标签"></textarea></label></article>')
    return '\n'.join(parts)+'</html>\n'


def write_new_or_identical(path, text):
    path = Path(path)
    if path.exists():
        if path.read_bytes() != text.encode('utf-8'):
            raise ValueError(f'refuse overwrite: {path}')
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode('utf-8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--corpus',default='eval_data/stage_two_v1')
    parser.add_argument('--out',default='annotations/stage_two_v1/workbook.html')
    args=parser.parse_args()
    manifest,chunks=load_corpus(args.corpus)
    output=Path(args.out).resolve()
    corpus=Path(args.corpus).resolve()
    if output == corpus or corpus in output.parents:
        raise ValueError('worksheet must be outside frozen corpus directory')
    write_new_or_identical(output,render_workbook(manifest,chunks))
    print(json.dumps(dict(chunks=len(chunks),corpus_fingerprint=EXPECTED_CORPUS,output=args.out,labels_created=0)))


if __name__ == '__main__':
    main()
