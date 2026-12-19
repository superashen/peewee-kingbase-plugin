"""Exercise real TLS handshakes against disposable KingbaseES clusters.

This script never changes the existing three-mode instances. It initializes a
short-lived cluster for each mode, permits only TLS over loopback, and checks
the server's session-level SSL view through the plugin's async entrypoints.
The required KingbaseES installations and asynckb must already be present.
"""

import asyncio
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import asynckb

from peewee_kingbase import create_database
from peewee_kingbase.playhouse.kingbase_db_url import aconnect


RESULT = Path(__file__).resolve().parent / 'results' / 'tls_server_live.json'
SERVER_ROOTS = {
    'mysql': Path('/home/wang/KES-V9R3C18-MySQL/KESRealPro/V009R003C018/Server'),
    'oracle': Path('/home/wang/KES-V9R2C16-Oracle/KESRealPro/V009R002C016/Server'),
    'sqlserver': Path('/home/wang/KES-V9R4C19-SQLServer/KESRealPro/V009R004C019/Server'),
}


def run(argv, *, env=None, timeout=180):
    proc = subprocess.run(argv, env=env, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=timeout)
    if proc.returncode:
        raise RuntimeError('%s exited %s: %s' % (
            Path(argv[0]).name, proc.returncode, proc.stdout[-1200:]))


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def certificate(base):
    key = base / 'server.key'
    crt = base / 'server.crt'
    run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-sha256',
         '-nodes', '-days', '1', '-subj', '/CN=localhost',
         '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1',
         '-keyout', str(key), '-out', str(crt)])
    key.chmod(0o600)
    return key, crt


async def fetch_tls(db):
    cursor = await db.aexecute_sql(
        'SELECT ssl, version, cipher FROM pg_stat_ssl '
        'WHERE pid = pg_backend_pid()')
    ssl_active, version, cipher = cursor.fetchone()
    mode_cursor = await db.aexecute_sql('SHOW database_mode')
    return bool(ssl_active), version, cipher, mode_cursor.fetchone()[0]


async def verify(mode, port, password):
    options = dict(host='127.0.0.1', port=port, user='tlsprobe',
                   password=password, ssl=True, command_timeout=15)
    db = create_database('template1', mode=mode, async_=True, **options)
    try:
        explicit = await fetch_tls(db)
    finally:
        await db.close_pool()

    url = 'kingbase://tlsprobe:%s@127.0.0.1:%s/template1' % (
        quote(password, safe=''), port)
    db = await aconnect(url, ssl=True, command_timeout=15)
    try:
        inferred = await fetch_tls(db)
    finally:
        await db.close_pool()

    plain = create_database('template1', mode=mode, async_=True,
                            **dict(options, ssl=False))
    try:
        try:
            await fetch_tls(plain)
        except Exception as exc:
            plaintext_rejected = type(exc).__name__
        else:
            raise AssertionError('unencrypted connection unexpectedly succeeded')
    finally:
        await plain.close_pool()

    for name, observed in [('explicit', explicit), ('inferred_url', inferred)]:
        if not observed[0] or observed[3] != mode or not observed[1]:
            raise AssertionError('%s TLS/mode assertion failed: %r' %
                                 (name, observed))

    direct = create_database('template1', mode=mode, async_=True,
                             **dict(options, direct_tls=True))
    try:
        try:
            direct_observed = await fetch_tls(direct)
        except Exception as exc:
            direct_tls = {'supported': False, 'error': type(exc).__name__}
        else:
            direct_tls = {'supported': bool(direct_observed[0]),
                          'version': direct_observed[1]}
    finally:
        await direct.close_pool()
    try:
        raw_direct = await asynckb.connect(
            database='template1', host='127.0.0.1', port=port,
            user='tlsprobe', password=password, ssl=True, direct_tls=True,
            kes_mode=mode, timeout=3)
    except Exception as exc:
        driver_direct_tls = {'supported': False,
                             'error': type(exc).__name__}
    else:
        try:
            driver_direct_tls = {'supported': True}
        finally:
            await raw_direct.close()

    configured = create_database(
        'template1', mode=mode, async_=True,
        **dict(options, statement_cache_size=0,
               server_settings={'application_name': 'peewee_tls_probe'}))
    try:
        app_name = (await configured.aexecute_sql('SHOW application_name')).fetchone()[0]
        if app_name != 'peewee_tls_probe':
            raise AssertionError('server_settings were not applied')
        raw = configured._state.conn.conn
        cache_size = raw._stmt_cache.get_max_size()
        if cache_size != 0:
            raise AssertionError('statement_cache_size was not applied')
    finally:
        await configured.close_pool()

    command_db = create_database('template1', mode=mode, async_=True,
                                 **dict(options, command_timeout=0.2))
    try:
        started = time.monotonic()
        try:
            await command_db.aexecute_sql('SELECT pg_sleep(1)')
        except Exception as exc:
            command_timeout = {'error': type(exc).__name__,
                               'elapsed_seconds': round(time.monotonic() - started, 2)}
        else:
            command_timeout = {'error': None,
                               'elapsed_seconds': round(time.monotonic() - started, 2)}
    finally:
        await command_db.close_pool()

    acquire_db = create_database('template1', mode=mode, async_=True,
                                 **dict(options, pool_size=1, pool_min_size=1,
                                        acquire_timeout=0.2))
    holding = asyncio.Event()
    release = asyncio.Event()

    async def hold_connection():
        await acquire_db.aconnect()
        holding.set()
        try:
            await release.wait()
        finally:
            await acquire_db.aclose()

    holder = asyncio.create_task(hold_connection())
    try:
        await asyncio.wait_for(holding.wait(), 5)
        started = time.monotonic()
        try:
            await acquire_db.aexecute_sql('SELECT 1')
        except Exception as exc:
            acquire_timeout = {'error': type(exc).__name__,
                               'elapsed_seconds': round(time.monotonic() - started, 2)}
        else:
            acquire_timeout = {'error': None,
                               'elapsed_seconds': round(time.monotonic() - started, 2)}
    finally:
        release.set()
        await holder
        await acquire_db.close_pool()

    return {'explicit': {'tls': explicit[0], 'version': explicit[1],
                         'cipher': explicit[2], 'mode': explicit[3]},
            'inferred_url': {'tls': inferred[0], 'version': inferred[1],
                             'cipher': inferred[2], 'mode': inferred[3]},
            'plaintext_rejected': plaintext_rejected,
            'direct_tls': direct_tls,
            'driver_direct_tls': driver_direct_tls,
            'server_settings_application_name': app_name,
            'statement_cache_size': cache_size,
            'command_timeout': command_timeout,
            'acquire_timeout': acquire_timeout}


async def verify_connect_timeout():
    """A TCP peer that never answers must obey the connect timeout."""
    async def stall(reader, writer):
        try:
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(stall, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    db = create_database('template1', mode='mysql', async_=True,
                         host='127.0.0.1', port=port, user='tlsprobe',
                         ssl=True, connect_timeout=0.2)
    try:
        started = time.monotonic()
        try:
            await asyncio.wait_for(db.aexecute_sql('SELECT 1'), 2)
        except Exception as exc:
            elapsed = round(time.monotonic() - started, 2)
            if elapsed >= 1:
                raise AssertionError('connect_timeout exceeded its budget') from exc
            return {'error': type(exc).__name__, 'elapsed_seconds': elapsed}
        raise AssertionError('silent TCP peer unexpectedly connected')
    finally:
        await db.close_pool()
        server.close()
        await server.wait_closed()


def cluster(mode, root, base, key, crt, password):
    data = base / ('data_' + mode)
    pwfile = base / ('password_' + mode)
    pwfile.write_text(password)
    pwfile.chmod(0o600)
    bin_dir = root / 'bin'
    env = os.environ.copy()
    env['LD_LIBRARY_PATH'] = str(root / 'lib') + os.pathsep + env.get(
        'LD_LIBRARY_PATH', '')
    try:
        run([str(bin_dir / 'initdb'), '-D', str(data), '-m', mode, '-U',
             'tlsprobe', '--auth-host=scram-sha-256', '--auth-local=trust',
             '--pwfile', str(pwfile)], env=env)
    finally:
        pwfile.unlink(missing_ok=True)
    port = free_port()
    with (data / 'kingbase.conf').open('a') as stream:
        stream.write("\nlisten_addresses = '127.0.0.1'\nport = %d\n"
                     "ssl = on\nssl_cert_file = '%s'\nssl_key_file = '%s'\n" %
                     (port, crt, key))
    hba = data / 'sys_hba.conf'
    hba.write_text('hostnossl all all 127.0.0.1/32 reject\n'
                   'hostssl all all 127.0.0.1/32 scram-sha-256\n' +
                   hba.read_text())
    ctl = str(bin_dir / 'sys_ctl')
    run([ctl, '-D', str(data), '-l', str(base / (mode + '.log')),
         '-w', 'start'], env=env)
    return ctl, data, env, port


def main():
    base = Path(tempfile.mkdtemp(prefix='peewee-kingbase-tls-'))
    base.chmod(0o700)
    active = None
    stopped = True
    results = {}
    try:
        key, crt = certificate(base)
        os.environ['SSL_CERT_FILE'] = str(crt)
        for mode, root in SERVER_ROOTS.items():
            password = secrets.token_urlsafe(24)
            active = cluster(mode, root, base, key, crt, password)
            stopped = False
            ctl, data, env, port = active
            try:
                results[mode] = asyncio.run(verify(mode, port, password))
                print('%s: TLS handshake, URL probe, plaintext rejection PASS' %
                      mode, flush=True)
            finally:
                run([ctl, '-D', str(data), '-m', 'fast', '-w', 'stop'],
                    env=env, timeout=60)
                stopped = True
                active = None
        results['connect_timeout_probe'] = asyncio.run(verify_connect_timeout())
        RESULT.parent.mkdir(exist_ok=True)
        RESULT.write_text(json.dumps(results, ensure_ascii=False, indent=2) +
                          '\n')
        print('Results:', RESULT)
    finally:
        if active is not None and not stopped:
            print('Temporary server may still be running; retained:', base)
        else:
            shutil.rmtree(base)


if __name__ == '__main__':
    main()
