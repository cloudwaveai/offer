"""Offline repeatable workload; all synthetic records live in a temporary directory."""
import importlib.util
import json
from pathlib import Path
import random
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def measure(function, repeats=15):
    samples = []
    for _ in range(repeats):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter()-started)*1000)
    return round(statistics.median(samples), 3)


def run(mode):
    baseline = ROOT/'desktop/build/performance'
    if mode == 'before':
        module = load(baseline/'baseline_store.py', 'desktop._benchmark_baseline')
        module.dedup = load(baseline/'baseline_dedup.py', 'desktop._baseline_dedup')
    else:
        from desktop import media_store as module
    Store = module.MediaStore
    generator = random.Random(317)
    platforms = ['weibo', 'douyin', 'toutiao', 'baidu']
    content = '性能测试内容，仅用于离线基准，包含原始搜索摘要以及实际正文。'*20
    raw = json.dumps({'metadata': 'x'*8192})
    with tempfile.TemporaryDirectory(prefix='offer-media-benchmark-') as temporary:
        db = Store(Path(temporary)/'media.sqlite3')
        task = db.enqueue('weibo', 'perf', {'strict_entity': False})
        db.claim()
        with db.connect() as connection:
            connection.executemany('''INSERT INTO posts(platform,platform_id,content,source_url,crawled_at,
                sentiment,sentiment_score,fingerprint,data) VALUES (?,?,?,?,?,?,?,?,?)''',
                [(platforms[i % 4], str(i), content, 'https://example.com/'+str(i), time.time(),
                  'neutral', 0, f'{generator.getrandbits(64):016x}', raw) for i in range(20000)])
            connection.executemany('INSERT INTO task_posts VALUES (?,?)', [(task['id'], i) for i in range(100, 121)])
        kwargs = {'summary': True} if mode == 'after' else {}
        listing = lambda: db.posts('weibo', **kwargs)
        small_task = lambda: db.posts('weibo', task_id=task['id'], **kwargs)
        payload_bytes = len(json.dumps(listing(), ensure_ascii=False).encode())
        statements = []
        original_connect = db.connect
        from contextlib import contextmanager
        @contextmanager
        def tracked():
            with original_connect() as connection:
                connection.set_trace_callback(statements.append)
                yield connection
        db.connect = tracked
        for _ in range(60): db.checkpoint(task['id'])
        writes = sum(sql.startswith('UPDATE tasks') for sql in statements)
        db.connect = original_connect
        records = [{'platform_id': 'new-'+str(i), 'content': 'perf '+''.join(generator.choices('abcdefghijklmnopqrstuvwxyz ', k=300)),
                    'source_url': 'https://example.com/new/'+str(i)} for i in range(200)]
        ingest_started = time.perf_counter()
        db.ingest(task['id'], records)
        ingest_ms = round((time.perf_counter()-ingest_started)*1000, 3)
        results = {'rows': 20000, 'list_median_ms': measure(listing), 'small_task_median_ms': measure(small_task),
                   'list_json_bytes': payload_bytes, 'ingest_200_ms': ingest_ms, 'checkpoint_writes_per_60_checks': writes}
    baseline.mkdir(parents=True, exist_ok=True)
    (baseline/(mode+'.json')).write_text(json.dumps(results, indent=2), encoding='utf-8')
    print(json.dumps(results))


if __name__ == '__main__': run(sys.argv[1])
