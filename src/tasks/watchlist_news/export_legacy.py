"""Export only adopted article text from the legacy audited ledger; never re-research."""
import argparse
import json
from pathlib import Path
from common import ROOT, identifier, read, sha


def export(run, output):
    ledger = read(run / 'workpapers/approved_ledger.json')
    raw = {r['document_id']: r for r in
           (json.loads(line) for line in (run / 'raw_article_data.jsonl').read_text().splitlines())}
    approved = {r['source_document_id']: r for r in ledger}
    texts = {}
    for document_id, decision in approved.items():
        original = Path(decision['html_path'])
        if not original.is_absolute():
            original = ROOT / original
        if sha(original) != decision['source_sha256']:
            raise ValueError('历史已审核原件哈希变化')
        row = raw[document_id]
        if row['original_sha256'] != decision['source_sha256']:
            raise ValueError('历史Raw data与已审核来源不一致')
        path = output / 'news' / (identifier(document_id) + '.md')
        content = (f'# {decision["source_headline"]}\n\n提供方：{decision["source_provider"]}；'
                   f'核实等级：{decision["verification_level"]}；原页日期：{decision["published_at_raw"]}\n\n'
                   f'[来源]({decision["source_url"]})；[原件]({original})；'
                   f'[原审核底稿]({run / "workpapers/approved_ledger.json"})\n\n'
                   f'本地来源ID：{document_id}。以下为原审核采用的提取正文，保留原提取范围；不新增事实或重新核定日期。\n\n'
                   f'{row["text_raw"]}\n')
        if path.exists() and path.read_text() != content:
            raise ValueError('已有最终正文内容不同，拒绝覆盖')
        texts[path] = content
    for path, content in texts.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(content)
    return len(texts)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(export(args.run.resolve(), args.output.resolve()))
