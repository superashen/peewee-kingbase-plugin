"""Controlled backend-disconnect checks against disposable Kingbase clusters.

Only sessions opened on this script's temporary loopback instances are killed.
Existing user instances are never touched.  The output contains no password.
"""

import asyncio
import json
import os
import secrets
import shutil
import tempfile
from pathlib import Path

import asynckb

from peewee_kingbase import create_database
from run_tls_server_live import SERVER_ROOTS, certificate, cluster, run


RESULT = Path(__file__).resolve().parent / 'results' / 'real_disconnect_live.json'


async def scalar(db, sql):
    return (await db.aexecute_sql(sql)).fetchone()[0]


async def terminate(admin, pid):
    ok = await admin.fetchval('SELECT pg_terminate_backend($1)', pid)
    if not ok:
        raise AssertionError('failed to terminate temporary backend %s' % pid)


async def make_db(mode, port, password):
    return create_database(
        'template1', mode=mode, async_=True, host='127.0.0.1', port=port,
        user='tlsprobe', password=password, ssl=True, pool_size=1,
        pool_min_size=1, acquire_timeout=2, connect_timeout=2)


async def close_pool_safely(db):
    try:
        await asyncio.wait_for(db.close_pool(), 4)
        return 'success'
    except Exception as exc:
        if db._pool is not None:
            db._pool.terminate()
        return type(exc).__name__


def pool_state(db):
    pool = db._pool
    if pool is None:
        return None
    holder = pool._holders[0]
    return {
        'queue_size': pool._queue.qsize(),
        'checked_out': holder._in_use is not None,
        'has_proxy': holder._proxy is not None,
        'physical_closed': None if holder._con is None else holder._con.is_closed(),
    }


async def direct_pool_idle_control(mode, port, password, admin):
    """Check whether the same idle disconnect exists without the plugin."""
    pool = await asynckb.create_pool(
        database='template1', host='127.0.0.1', port=port,
        user='tlsprobe', password=password, ssl=True, kes_mode=mode,
        min_size=1, max_size=1)
    result = {}
    try:
        raw = await pool.acquire()
        old_pid = await raw.fetchval('SELECT pg_backend_pid()')
        await pool.release(raw)
        await terminate(admin, old_pid)
        try:
            raw = await asyncio.wait_for(pool.acquire(), 3)
            result['first_acquire'] = 'success'
            try:
                result['first_query'] = await raw.fetchval('SELECT 1')
            except Exception as exc:
                result['first_query'] = type(exc).__name__
            await pool.release(raw)
        except Exception as exc:
            result['first_acquire'] = type(exc).__name__
        try:
            raw = await asyncio.wait_for(pool.acquire(), 3)
            result['next_acquire'] = 'success'
            await pool.release(raw)
        except Exception as exc:
            result['next_acquire'] = type(exc).__name__
    finally:
        try:
            await asyncio.wait_for(pool.close(), 4)
            result['pool_close'] = 'success'
        except Exception as exc:
            result['pool_close'] = type(exc).__name__
            pool.terminate()
    return result


async def verify(mode, port, password):
    admin = await asynckb.connect(
        database='template1', host='127.0.0.1', port=port,
        user='tlsprobe', password=password, ssl=True, kes_mode=mode)
    outcome = {}
    try:
        # A pool entry killed while idle must not contaminate the next borrower.
        db = await make_db(mode, port, password)
        try:
            print('%s: idle started' % mode, flush=True)
            old_pid = await scalar(db, 'SELECT pg_backend_pid()')
            await db.aclose()
            await terminate(admin, old_pid)
            try:
                new_pid = await scalar(db, 'SELECT pg_backend_pid()')
                outcome['idle_reborrow'] = {
                    'first_attempt': 'success', 'new_backend': new_pid != old_pid}
            except Exception as exc:
                outcome['idle_reborrow'] = {
                    'first_attempt': type(exc).__name__,
                    'first_error': str(exc)[:240]}
                try:
                    await db.aclose()
                    new_pid = await scalar(db, 'SELECT pg_backend_pid()')
                    outcome['idle_reborrow']['after_close'] = 'success'
                    outcome['idle_reborrow']['new_backend'] = new_pid != old_pid
                except Exception as retry_exc:
                    outcome['idle_reborrow']['after_close'] = type(retry_exc).__name__
                    outcome['idle_reborrow']['close_error'] = str(retry_exc)[:240]
        finally:
            outcome['idle_pool_close'] = await close_pool_safely(db)
            print('%s: idle finished %s' % (mode, outcome['idle_pool_close']),
                  flush=True)

        outcome['direct_driver_idle_control'] = await direct_pool_idle_control(
            mode, port, password, admin)

        # Kill a backend during an actual query.  Observe error propagation,
        # cleanup, and whether the same one-slot pool can serve another task.
        db = await make_db(mode, port, password)
        print('%s: inflight started' % mode, flush=True)
        ready = asyncio.Event()
        query_pid = None

        async def query_worker():
            nonlocal query_pid
            query_pid = await scalar(db, 'SELECT pg_backend_pid()')
            ready.set()
            try:
                await db.aexecute_sql('SELECT pg_sleep(10)')
                return {'query': 'unexpected success'}
            except Exception as exc:
                return {'query': type(exc).__name__}
            finally:
                try:
                    await db.aclose()
                except Exception as exc:
                    outcome['inflight_close_error'] = type(exc).__name__

        try:
            worker = asyncio.create_task(query_worker())
            await asyncio.wait_for(ready.wait(), 5)
            await asyncio.sleep(0.2)
            await terminate(admin, query_pid)
            outcome['inflight'] = await asyncio.wait_for(worker, 5)
            try:
                recovered = await asyncio.wait_for(
                    scalar(db, 'SELECT pg_backend_pid()'), 5)
                outcome['inflight']['next_request'] = 'success'
                outcome['inflight']['new_backend'] = recovered != query_pid
                await db.aclose()
            except Exception as exc:
                outcome['inflight']['next_request'] = type(exc).__name__
        finally:
            outcome['inflight_pool_close'] = await close_pool_safely(db)
            print('%s: inflight finished %s' %
                  (mode, outcome['inflight_pool_close']), flush=True)

        # Cancellation while the server is executing must propagate and free
        # the slot.  This is separate from a network disconnect.
        db = await make_db(mode, port, password)
        started = asyncio.Event()

        async def cancelled_worker():
            await scalar(db, 'SELECT pg_backend_pid()')
            started.set()
            try:
                await db.aexecute_sql('SELECT pg_sleep(10)')
            finally:
                try:
                    await db.aclose()
                except Exception as exc:
                    outcome['cancel_close_error'] = type(exc).__name__

        try:
            worker = asyncio.create_task(cancelled_worker())
            await asyncio.wait_for(started.wait(), 5)
            await asyncio.sleep(0.2)
            worker.cancel()
            try:
                await asyncio.wait_for(worker, 5)
                outcome['cancel'] = {'propagated': False}
            except asyncio.CancelledError:
                outcome['cancel'] = {'propagated': True}
            try:
                await asyncio.wait_for(scalar(db, 'SELECT 1'), 5)
                outcome['cancel']['next_request'] = 'success'
                await db.aclose()
            except Exception as exc:
                outcome['cancel']['next_request'] = type(exc).__name__
        finally:
            outcome['cancel_pool_close'] = await close_pool_safely(db)

        # Observe whether a business exception remains visible if rollback
        # fails after a true network disconnect, and test the next borrower.
        db = await make_db(mode, port, password)
        print('%s: transaction started' % mode, flush=True)
        try:
            try:
                async with db.atomic():
                    tx_pid = await scalar(db, 'SELECT pg_backend_pid()')
                    await terminate(admin, tx_pid)
                    raise ValueError('business-sentinel')
            except Exception as exc:
                chain = []
                current = exc
                while current is not None and len(chain) < 8:
                    chain.append(type(current).__name__)
                    current = current.__context__
                outcome['transaction'] = {
                    'visible_error': type(exc).__name__,
                    'visible_message': str(exc)[:240],
                    'business_error_is_primary': str(exc) == 'business-sentinel',
                    'business_error_in_chain': 'ValueError' in chain,
                    'exception_chain': chain}
            outcome['transaction']['after_exit_pool'] = pool_state(db)
            try:
                await db.aclose()
                outcome['transaction']['close'] = 'success'
            except Exception as exc:
                outcome['transaction']['close'] = type(exc).__name__
                outcome['transaction']['close_error'] = str(exc)[:240]
            outcome['transaction']['after_close_pool'] = pool_state(db)
            try:
                after_tx = await asyncio.wait_for(
                    scalar(db, 'SELECT pg_backend_pid()'), 5)
                outcome['transaction']['next_request'] = 'success'
                outcome['transaction']['new_backend'] = after_tx != tx_pid
                await db.aclose()
            except Exception as exc:
                outcome['transaction']['next_request'] = type(exc).__name__
                outcome['transaction']['next_error'] = str(exc)[:240]
            outcome['transaction']['after_next_pool'] = pool_state(db)
        finally:
            outcome['transaction_pool_close'] = await close_pool_safely(db)
            print('%s: transaction finished %s' %
                  (mode, outcome['transaction_pool_close']), flush=True)
    finally:
        await admin.close()
    return outcome


def main():
    base = Path(tempfile.mkdtemp(prefix='peewee-kingbase-disconnect-'))
    base.chmod(0o700)
    active = None
    results = {}
    try:
        key, crt = certificate(base)
        os.environ['SSL_CERT_FILE'] = str(crt)
        selected = os.environ.get('KB_DISCONNECT_MODES')
        modes = selected.split(',') if selected else SERVER_ROOTS
        for mode in modes:
            root = SERVER_ROOTS[mode]
            password = secrets.token_urlsafe(24)
            active = cluster(mode, root, base, key, crt, password)
            ctl, data, env, port = active
            try:
                results[mode] = asyncio.run(asyncio.wait_for(
                    verify(mode, port, password), 35))
                print('%s: %s' % (mode, json.dumps(results[mode])), flush=True)
            finally:
                run([ctl, '-D', str(data), '-m', 'fast', '-w', 'stop'],
                    env=env, timeout=60)
                active = None
        RESULT.parent.mkdir(exist_ok=True)
        RESULT.write_text(json.dumps(results, ensure_ascii=False, indent=2) + '\n')
        print('Results:', RESULT)
    finally:
        if active is not None:
            print('Temporary server may still be running; retained:', base)
        else:
            shutil.rmtree(base)


if __name__ == '__main__':
    main()
