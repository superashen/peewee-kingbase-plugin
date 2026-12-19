"""Sustained three-mode async pool and transaction test on disposable tables."""

import argparse
import asyncio
import json
from pathlib import Path
import time
from uuid import uuid4

from peewee import IntegerField

from peewee_kingbase import create_database
from run_plugin_pending_live import safe_error
from smoke_clean_peewee import settings


RESULT = Path(__file__).resolve().parent / 'results' / 'async_sustained_latest.json'


def rss_kib():
    for line in Path('/proc/self/status').read_text().splitlines():
        if line.startswith('VmRSS:'):
            return int(line.split()[1])
    return None


async def run_mode(mode, seconds, workers):
    database, options = settings(mode)
    db = create_database(database, mode=mode, async_=True,
                         pool_size=workers, pool_min_size=1, **options)
    table = 'kbas_' + uuid4().hex[:10]

    class Counter(db.Model):
        id = IntegerField(primary_key=True)
        value = IntegerField()

        class Meta:
            table_name = table

    created = False
    try:
        await db.acreate_tables([Counter], safe=False)
        created = True
        for worker_id in range(1, workers + 1):
            await Counter.acreate(id=worker_id, value=0)
        # Setup used the main task's pool slot. Return it before workers run.
        await db.aclose()
        deadline = time.monotonic() + seconds

        async def worker(worker_id):
            completed = 0
            async with db:
                while time.monotonic() < deadline:
                    async with db.atomic():
                        await db.aexecute_sql(
                            'UPDATE %s SET value=value+1 WHERE id=%%s' % table,
                            (worker_id,))
                        row = (await db.aexecute_sql(
                            'SELECT value FROM %s WHERE id=%%s' % table,
                            (worker_id,))).fetchone()
                        assert row == (completed + 1,), (mode, worker_id, row)
                    completed += 1
            return completed

        counts = await asyncio.gather(
            *(worker(worker_id) for worker_id in range(1, workers + 1)))
        final = [tuple(row) for row in (await db.aexecute_sql(
            'SELECT id, value FROM %s ORDER BY id' % table)).fetchall()]
        assert final == [(i, counts[i - 1]) for i in range(1, workers + 1)], (
            mode, final, counts)
        return {'status': 'pass', 'workers': workers,
                'committed_transactions': sum(counts),
                'per_worker': counts, 'final_rows': final}
    except Exception as exc:
        return {'status': 'fail', 'error': safe_error(exc)}
    finally:
        try:
            if created:
                await db.adrop_tables([Counter], safe=True)
        finally:
            await db.close_pool()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--seconds', type=int, default=300)
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    if args.seconds < 1 or args.workers < 1:
        parser.error('seconds and workers must be positive')
    started = time.monotonic()
    jobs = {mode: asyncio.create_task(run_mode(mode, args.seconds, args.workers))
            for mode in ('mysql', 'oracle', 'sqlserver')}
    samples = []
    while not all(job.done() for job in jobs.values()):
        samples.append({'elapsed_seconds': round(time.monotonic() - started, 1),
                        'rss_kib': rss_kib()})
        print('elapsed', samples[-1]['elapsed_seconds'],
              'completed_modes', sum(job.done() for job in jobs.values()),
              flush=True)
        await asyncio.wait(jobs.values(), timeout=min(30, args.seconds),
                           return_when=asyncio.ALL_COMPLETED)
    results = {mode: await job for mode, job in jobs.items()}
    report = {'scenario': 'three async pools, independent rows, concurrent '
                          'UPDATE/SELECT/atomic with final committed-value check',
              'configured_seconds': args.seconds,
              'workers_per_mode': args.workers,
              'elapsed_seconds': round(time.monotonic() - started, 2),
              'rss_samples_kib': samples, 'results': results}
    RESULT.parent.mkdir(exist_ok=True)
    RESULT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print('summary', {mode: item['status'] for mode, item in results.items()},
          'result:', RESULT, flush=True)
    return int(any(item['status'] != 'pass' for item in results.values()))


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
