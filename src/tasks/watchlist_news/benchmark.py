"""Repeatable offline collection benchmark; synthetic timings are not production speedups."""
import argparse
import asyncio
import json
from pathlib import Path
import statistics
import sys
import time
import uuid
from unittest.mock import patch

from common import ROOT, dt, fingerprint, now, read, write
import collect
import review
from src.tasks.append_journal import append_jsonl

sys.path.insert(0, str(Path(__file__).resolve().parent / 'tests'))
from fake_browser import BrowserFixture
from fixture_scope import fixture_init


def baseline_metadata(path):
    path = Path(path)
    meta = read(path / 'run.json')
    rows = [json.loads(x) for x in (path / 'workpapers/stages.jsonl').read_text().splitlines() if x.strip()]
    stages = [{k: row[k] for k in ('stage', 'at', 'event', 'started_at', 'completed_at', 'elapsed_seconds') if k in row}
              for row in rows]
    files, modes = [], {}
    for file in sorted((path / 'workpapers').glob('*_access.json')):
        accesses = read(file)
        captures = [cap for row in accesses for cap in row.get('attempts', [row])]
        timestamps = sorted(dt(cap['retrieved_at']) for cap in captures if cap.get('retrieved_at'))
        for cap in captures:
            mode = cap.get('mode', 'rss')
            modes[mode] = modes.get(mode, 0) + 1
        files.append(dict(file=file.name, targets=len(accesses), attempts=len(captures),
                          attempt_start_span_seconds=(timestamps[-1]-timestamps[0]).total_seconds() if timestamps else 0,
                          elapsed_records=sum('elapsed_seconds' in cap for cap in captures)))
    return dict(path=str(path), research_seconds=(dt(meta['completed_at'])-dt(meta['started_at'])).total_seconds(),
                company_count=len(meta['windows']), stages=stages, access_counts=files, modes=modes,
                browser_attempt_start_span_sum_seconds=sum(x['attempt_start_span_seconds'] for x in files if x['file'] != 'rss_access.json'),
                legacy_fixed_wait_seconds=modes.get('headless', 0)*1.8+modes.get('normal', 0)*3.5,
                limitation='旧记录只有阶段及attempt开始，首末跨度不含最后一次耗时；Agent整理、采集尾段及其他未计时区间不能精确拆分。')


def fixture_run(base):
    base.mkdir(parents=True)
    watchlist, sources, media = base / 'watchlist.json', base / 'sources.json', base / 'media.json'
    write(watchlist, {'companies': [dict(company_id='synthetic', display_name='合成负载', enabled=True,
                     securities=[dict(market='US', ticker='SYNTHETIC')])]})
    write(sources, {})
    write(media, {'version': 1, 'sources': []})
    return fixture_init(base / 'news', watchlist, sources, '2026-01-01T08:00:00+08:00',
                           ['2026-01-01T08:00:00+08:00'], 'Asia/Shanghai', media_sources=media)


def incremental_benchmark(output, repeats):
    """Measure actual local journal writes and controlled independent-stage overlap."""
    records = [dict(company_id='synthetic', lang='en', query=f'Fixture after:2025-10-{i % 28 + 1:02d}',
                    success=True, path=f'originals/synthetic/{i}.xml', sha256='f' * 64,
                    limitation='合成索引取得；正文及日期未核实', retrieved_at='2026-01-01T08:00:00+08:00')
               for i in range(400)]
    journal_rows, overlap_rows = [], []
    for repetition in range(repeats):
        folder = output / 'incremental' / str(repetition)
        folder.mkdir(parents=True)
        legacy = folder / 'legacy.json'
        tick, legacy_bytes = time.monotonic(), 0
        for size in range(1, len(records) + 1):
            write(legacy, records[:size])
            legacy_bytes += legacy.stat().st_size
        legacy_seconds = time.monotonic() - tick
        journal, projection = folder / 'rss_access.jsonl', folder / 'rss_access.json'
        tick = time.monotonic()
        for row in records:
            append_jsonl(journal, row)
        write(projection, records)
        journal_rows.append(dict(records=len(records), legacy_serialized_bytes=legacy_bytes,
                                 incremental_serialized_bytes=journal.stat().st_size + projection.stat().st_size,
                                 legacy_elapsed_seconds=legacy_seconds,
                                 incremental_elapsed_seconds=time.monotonic() - tick))
        run = fixture_run(folder / 'overlap')
        async def official(*args, **kwargs):
            await asyncio.sleep(.04)
        def rss(*args, **kwargs):
            time.sleep(.04)
        tick = time.monotonic()
        rss()
        asyncio.run(official())
        serial = time.monotonic() - tick
        with patch.object(collect, 'rss', side_effect=rss), patch.object(collect, 'pages', side_effect=official):
            tick = time.monotonic()
            asyncio.run(collect.collect(run))
            concurrent = time.monotonic() - tick
        overlap_rows.append(dict(serial_seconds=serial, overlapped_seconds=concurrent))
    return dict(journal=journal_rows, overlap=overlap_rows,
                write_bytes_ratio=statistics.median(x['legacy_serialized_bytes'] / x['incremental_serialized_bytes']
                                                   for x in journal_rows),
                overlap_speedup=statistics.median(x['serial_seconds'] / x['overlapped_seconds'] for x in overlap_rows),
                limitations=['400条合成回执；计入实际序列化并写入的日志及一次汇总字节，不包含文件系统放大或SQLite事务字节。',
                             '两个40ms模拟独立阶段；未测真实网络、浏览器或端到端耗时。'])


def benchmark(output, repeats=3, baseline=None):
    output = Path(output).resolve()
    if output.is_relative_to(ROOT / 'orch/news') or output.is_relative_to(ROOT / 'records/news') or output.is_relative_to(ROOT / 'output/news'):
        raise ValueError('基准产物不能写生产新闻目录')
    output = output / ('benchmark-' + uuid.uuid4().hex[:12])
    output.mkdir(parents=True)
    targets = [dict(company_id='synthetic', key=str(i), kind='article',
                    url='https://example.org/' + ('fallback-' if i % 3 == 0 else 'article-') + str(i)) for i in range(24)]
    measurements = []
    last_run = None
    for name, workers, legacy_wait in [('serial_legacy_wait_model', 1, True),
                                       ('serial_bounded_wait_model', 1, False), ('bounded_parallel_model', 4, False)]:
        elapsed = []
        for repetition in range(repeats):
            run = fixture_run(output / name / str(repetition))
            fixture = BrowserFixture(delay=0.005)
            async def ready(page, target):
                # Old 1.8/3.5s waits use a 0.01 time scale; new readiness is a controlled 8ms fixture.
                await asyncio.sleep((0.018 if page.mode == 'headless' else 0.035) if legacy_wait else 0.008)
                return dict(selected=True, stable=True, semantic_review_required=True)
            tick = time.monotonic()
            with patch('playwright.async_api.async_playwright', return_value=fixture), patch('collect.wait_ready', side_effect=ready):
                asyncio.run(collect.pages(run, targets, 'fixture', headless_workers=workers, normal_workers=1))
            duration = time.monotonic()-tick
            accesses = read(run / 'workpapers/fixture_access.json')
            assert len(accesses) == len(targets) and all(row['complete'] and row['success'] for row in accesses)
            assert sum(len(row['attempts']) for row in accesses) == 32
            elapsed.append(duration)
            last_run = run
        measurements.append(dict(scenario=name, elapsed_seconds=elapsed, median_seconds=statistics.median(elapsed),
                                 headless_workers=workers, normal_workers=1, targets=24, attempts=32))
    packet_path = review.packet(last_run)
    candidates = read(last_run / 'workpapers/article_candidates.json')
    legacy = [{**candidate, 'body_raw': (last_run / candidate['body_path']).read_text()} for candidate in candidates]
    old_json = json.dumps(legacy, ensure_ascii=False, indent=2)
    main_text = packet_path.read_text()
    result = dict(measured_at=now(), assets=fingerprint(), workload='24合成目标，8个headless失败后normal成功；完全离线',
                  scenarios=measurements,
                  incremental=incremental_benchmark(output, repeats),
                  collection_model_speedup=measurements[0]['median_seconds']/measurements[2]['median_seconds'],
                  concurrency_only_speedup=measurements[1]['median_seconds']/measurements[2]['median_seconds'],
                  packet=dict(legacy_combined_characters=len(old_json), main_index_characters=len(main_text),
                              legacy_combined_bytes=len(old_json.encode()), main_index_bytes=len(main_text.encode()),
                              full_evidence_preserved=True, packet_path=str(packet_path)),
                  limitations=['局部模拟采集速度；固定等待采用0.01时间比例，DOM稳定性由独立行为测试核验。',
                               '主索引体量只代表首轮读取；全部正文、日期和人工审核仍须按需读取，未测真实token消耗。',
                               '未测生产网络、完整名单、Agent研究整理及端到端提速；禁止外推整轮分钟数。'])
    if baseline:
        result['baseline'] = baseline_metadata(baseline)
    write(output / 'result.json', result)
    return output / 'result.json'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 10:
        parser.error('repeats范围1—10')
    print(benchmark(args.output, args.repeats, args.baseline))
