"""Async plugin latency and short concurrency checks, with disposable tables."""

import asyncio
import json
from pathlib import Path
import statistics
import time
from uuid import uuid4

from peewee_kingbase import create_database
from run_plugin_pending_live import safe_error
from smoke_clean_peewee import settings


RESULTS = Path(__file__).resolve().parent / 'results'


async def run_mode(mode, iterations=100, seconds=30):
    database, options = settings(mode)
    table = 'kbp_aperf_' + uuid4().hex[:8]
    fixture = create_database(database, mode=mode, **options)
    db = create_database(database, mode=mode, async_=True, pool_size=5,
                         **options)
    fixture.execute_sql('CREATE TABLE %s(id INTEGER PRIMARY KEY, v INTEGER NOT NULL)' % table)
    for row_id in range(1, 6):
        fixture.execute_sql('INSERT INTO %s VALUES (%%s,0)' % table, (row_id,))
    async def transaction(row_id):
        async with db.atomic():
            await db.run(lambda: db.execute_sql(
                'UPDATE %s SET v=v+1 WHERE id=%%s' % table, (row_id,)))
            return await db.run(lambda: int(db.execute_sql(
                'SELECT v FROM %s WHERE id=%%s' % table,
                (row_id,)).fetchone()[0]))
    try:
        for _ in range(20):
            await transaction(1)
        times = []
        for _ in range(iterations):
            started = time.perf_counter()
            await transaction(1)
            times.append(time.perf_counter()-started)
        assert int(fixture.execute_sql('SELECT v FROM %s WHERE id=1' % table
                                     ).fetchone()[0]) == 20+iterations
        ordered = sorted(times)
        bench = {'iterations': iterations,
                 'p50_ms': round(statistics.median(ordered)*1000,3),
                 'p95_ms': round(ordered[int(.95*(len(ordered)-1))]*1000,3),
                 'throughput_tps': round(iterations/sum(times),2),
                 'correct_final_value': True}
        deadline = time.monotonic()+seconds
        async def worker(row_id):
            count = 0
            while time.monotonic() < deadline:
                assert await transaction(row_id) == count+1
                count += 1
                await asyncio.sleep(.1)
            return count
        start = time.monotonic()
        counts = await asyncio.gather(*(worker(i) for i in range(2,6)))
        elapsed = time.monotonic()-start
        actual = [x[0] for x in fixture.execute_sql(
            'SELECT v FROM %s WHERE id BETWEEN 2 AND 5 ORDER BY id' % table)]
        assert actual == counts, (actual, counts)
        return {'status': 'pass', 'benchmark': bench,
                'stress': {'tasks': 4, 'seconds': round(elapsed,3),
                           'transactions': sum(counts),
                           'throughput_tps': round(sum(counts)/elapsed,2),
                           'correct_final_values': True}}
    except Exception as exc:
        return {'status': 'fail', 'error': safe_error(exc)}
    finally:
        await db.close_pool()
        try:
            fixture.execute_sql('DROP TABLE IF EXISTS %s' % table)
        finally:
            fixture.close()


async def main():
    results = {}
    for mode in ('mysql', 'oracle', 'sqlserver'):
        print('running', mode, flush=True)
        results[mode] = await run_mode(mode)
        print(mode, results[mode]['status'], flush=True)
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / 'plugin_async_perf_2026-12-13.json'
    path.write_text(json.dumps(results, ensure_ascii=False, indent=2)+'\n')
    print('result:', path)
    return int(any(v['status'] == 'fail' for v in results.values()))


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
