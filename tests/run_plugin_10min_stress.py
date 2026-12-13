"""Exploratory 10-minute concurrent stress against three plugin modes.

Each mode uses its own disposable table and four independent rows.  This is
an exploratory durability run, not a product performance threshold.
"""

import concurrent.futures
import json
import os
from pathlib import Path
import resource
import time

from peewee_kingbase import create_database
from run_plugin_pending_live import perf, safe_error
from smoke_clean_peewee import settings


RESULTS = Path(__file__).resolve().parent / 'results'


def rss_kib():
    try:
        for line in Path('/proc/self/status').read_text().splitlines():
            if line.startswith('VmRSS:'):
                return int(line.split()[1])
    except OSError:
        pass
    return None


def run_mode(mode, duration):
    database, options = settings(mode)
    db = create_database(database, mode=mode, **options)
    try:
        db.connect()
        actual = str(db.execute_sql('SHOW database_mode').fetchone()[0]).lower()
        assert actual == mode
        return {'status': 'pass', 'detail': perf(db, mode, 100, duration)}
    except Exception as exc:
        return {'status': 'fail', 'error': safe_error(exc)}
    finally:
        if not db.is_closed():
            db.close()


def main():
    duration = 600
    started = time.monotonic()
    readings = []
    modes = ('mysql', 'oracle', 'sqlserver')
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
        jobs = {mode: executor.submit(run_mode, mode, duration) for mode in modes}
        while not all(job.done() for job in jobs.values()):
            readings.append({'elapsed_seconds': round(time.monotonic()-started, 1),
                             'rss_kib': rss_kib()})
            print('elapsed', readings[-1]['elapsed_seconds'],
                  's; modes_done', sum(job.done() for job in jobs.values()),
                  flush=True)
            time.sleep(60)
        results = {mode: job.result() for mode, job in jobs.items()}
    report = {'scenario': 'three modes in parallel, four worker connections per mode, '
                          'per-worker independent-row UPDATE/SELECT/COMMIT',
              'configured_seconds': duration,
              'total_elapsed_seconds': round(time.monotonic()-started, 2),
              'process_rss_samples_kib': readings,
              'results': results}
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / 'plugin_10min_stress_2026-12-13.json'
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n')
    print('result:', path)
    print({mode: item['status'] for mode, item in results.items()})
    return int(any(item['status'] != 'pass' for item in results.values()))


if __name__ == '__main__':
    raise SystemExit(main())
