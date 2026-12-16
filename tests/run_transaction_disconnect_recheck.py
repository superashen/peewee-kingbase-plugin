"""Recheck transaction-disconnect recovery on disposable local KES servers."""

import asyncio
import json
import os
import secrets
import shutil
import tempfile
import traceback
from pathlib import Path

import asynckb

from run_real_disconnect_live import close_pool_safely, make_db, scalar, terminate
from run_tls_server_live import SERVER_ROOTS, certificate, cluster, run


RESULT = Path(__file__).resolve().parent / 'results' / 'transaction_disconnect_recheck.json'


def pool_state(pool):
    if pool is None:
        return None
    holder = pool._holders[0]
    return {
        'queue_size': pool._queue.qsize(),
        'checked_out': holder._in_use is not None,
        'has_proxy': holder._proxy is not None,
        'physical_closed': None if holder._con is None else holder._con.is_closed(),
    }


def error(exc):
    return {
        'type': type(exc).__name__,
        'message': str(exc)[:250],
        'trace_tail': traceback.format_exception(type(exc), exc, exc.__traceback__)[-2:],
    }


async def plugin_trial(mode, port, password, admin):
    db = await make_db(mode, port, password)
    outcome = {}
    try:
        try:
            async with db.atomic():
                pid = await scalar(db, 'SELECT pg_backend_pid()')
                await terminate(admin, pid)
                raise ValueError('business-sentinel')
        except Exception as exc:
            outcome['exit_error'] = error(exc)
        outcome['after_exit'] = pool_state(db._pool)
        try:
            await db.aclose()
            outcome['aclose'] = 'success'
        except Exception as exc:
            outcome['aclose'] = error(exc)
        outcome['after_aclose'] = pool_state(db._pool)
        try:
            outcome['next_query'] = await asyncio.wait_for(
                scalar(db, 'SELECT 1'), 4)
        except Exception as exc:
            outcome['next_query'] = error(exc)
        outcome['after_next'] = pool_state(db._pool)
        try:
            await db.aclose()
        except Exception as exc:
            outcome['final_aclose'] = error(exc)
    finally:
        outcome['pool_close'] = await close_pool_safely(db)
    return outcome


async def driver_trial(mode, port, password, admin):
    pool = await asynckb.create_pool(
        database='template1', host='127.0.0.1', port=port,
        user='tlsprobe', password=password, ssl=True, kes_mode=mode,
        min_size=1, max_size=1)
    outcome = {}
    try:
        raw = await pool.acquire()
        try:
            async with raw.transaction():
                pid = await raw.fetchval('SELECT pg_backend_pid()')
                await terminate(admin, pid)
                raise ValueError('business-sentinel')
        except Exception as exc:
            outcome['exit_error'] = error(exc)
        outcome['after_exit'] = pool_state(pool)
        try:
            await asyncio.wait_for(pool.release(raw), 4)
            outcome['release'] = 'success'
        except Exception as exc:
            outcome['release'] = error(exc)
        outcome['after_release'] = pool_state(pool)
        try:
            raw2 = await asyncio.wait_for(pool.acquire(), 4)
            try:
                outcome['next_query'] = await raw2.fetchval('SELECT 1')
            finally:
                await pool.release(raw2)
        except Exception as exc:
            outcome['next_query'] = error(exc)
        outcome['after_next'] = pool_state(pool)
    finally:
        try:
            await asyncio.wait_for(pool.close(), 4)
            outcome['pool_close'] = 'success'
        except Exception as exc:
            outcome['pool_close'] = error(exc)
            pool.terminate()
    return outcome


async def verify(mode, port, password, repeat):
    admin = await asynckb.connect(
        database='template1', host='127.0.0.1', port=port,
        user='tlsprobe', password=password, ssl=True, kes_mode=mode)
    try:
        trials = []
        for index in range(repeat):
            plugin = await plugin_trial(mode, port, password, admin)
            driver = await driver_trial(mode, port, password, admin)
            trials.append({'plugin': plugin, 'driver': driver})
            print(mode, index + 1, 'plugin', plugin['next_query'],
                  'driver', driver['next_query'], flush=True)
        return trials
    finally:
        await admin.close()


def main():
    base = Path(tempfile.mkdtemp(prefix='peewee-tx-disconnect-'))
    base.chmod(0o700)
    active = None
    results = {}
    try:
        key, crt = certificate(base)
        os.environ['SSL_CERT_FILE'] = str(crt)
        modes = os.environ.get('KB_DISCONNECT_MODES', 'mysql,oracle,sqlserver').split(',')
        repeat = int(os.environ.get('KB_DISCONNECT_REPEAT', '3'))
        for mode in modes:
            password = secrets.token_urlsafe(24)
            active = cluster(mode, SERVER_ROOTS[mode], base, key, crt, password)
            ctl, data, env, port = active
            try:
                results[mode] = asyncio.run(verify(mode, port, password, repeat))
            finally:
                run([ctl, '-D', str(data), '-m', 'fast', '-w', 'stop'],
                    env=env, timeout=60)
                active = None
        RESULT.parent.mkdir(exist_ok=True)
        RESULT.write_text(json.dumps(results, ensure_ascii=False, indent=2) + '\n')
        print('Results:', RESULT, flush=True)
    finally:
        if active is not None:
            print('Temporary server may still be running; retained:', base)
        else:
            shutil.rmtree(base)


if __name__ == '__main__':
    main()
