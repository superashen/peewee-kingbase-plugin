"""Kingbase URL factory.  No changes to ``playhouse.db_url`` are required."""

from urllib.parse import parse_qs, unquote, urlsplit

from . import create_database
from .dialects._mode import ModeMismatchError, normalize_mode


class ModeDetectionError(RuntimeError):
    """A short-lived probe could not determine the instance dialect."""


def _parse(url, mode, pooled):
    parsed = urlsplit(url)
    if parsed.scheme != 'kingbase':
        raise ValueError('URL scheme must be kingbase')
    if not parsed.hostname or not parsed.path or parsed.path == '/':
        raise ValueError('Kingbase URL requires a host and database')
    query = parse_qs(parsed.query, keep_blank_values=True)
    allowed = {'mode', 'pooled', 'pool_size', 'pool_min_size',
               'max_connections', 'stale_timeout'}
    if set(query) - allowed or any(len(values) != 1 for values in query.values()):
        raise ValueError('unknown or repeated Kingbase URL option')
    url_mode = query.pop('mode', [None])[0]
    if url_mode is not None:
        url_mode = normalize_mode(url_mode)
    if mode is not None:
        mode = normalize_mode(mode)
    if url_mode and mode and url_mode != mode:
        raise ModeMismatchError('URL mode conflicts with mode argument')
    mode = mode or url_mode
    url_pooled = query.pop('pooled', [None])[0]
    if url_pooled is not None:
        if url_pooled.lower() not in ('true', 'false'):
            raise ValueError('pooled must be true or false')
        url_pooled = url_pooled.lower() == 'true'
        if pooled is not None and pooled != url_pooled:
            raise ValueError('URL pooled option conflicts with pooled argument')
        pooled = url_pooled
    kwargs = {key: int(values[0]) for key, values in query.items()}
    kwargs.update(host=parsed.hostname, port=parsed.port or 54321)
    if parsed.username is not None:
        kwargs['user'] = unquote(parsed.username)
    if parsed.password is not None:
        kwargs['password'] = unquote(parsed.password)
    return unquote(parsed.path[1:]), mode, bool(pooled), kwargs


def _detected(value):
    if isinstance(value, (tuple, list)):
        value = value[0] if len(value) == 1 else None
    try:
        return normalize_mode(value.strip() if isinstance(value, str) else value)
    except (ValueError, AttributeError) as exc:
        raise ModeDetectionError('unrecognized database_mode') from exc


def _probe_sync(database, kwargs):
    from .dialects.base import _preload_kingbase_client_libs
    _preload_kingbase_client_libs()
    import ksycopg2
    conn = None
    try:
        conn = ksycopg2.connect(dbname=database, **{
            key: value for key, value in kwargs.items()
            if key in ('host', 'port', 'user', 'password')})
        cursor = conn.cursor()
        try:
            cursor.execute('SHOW database_mode')
            return _detected(cursor.fetchone())
        finally:
            cursor.close()
    except Exception as exc:
        raise ModeDetectionError('could not detect Kingbase instance mode') from exc
    finally:
        if conn is not None:
            conn.close()


async def _probe_async(database, kwargs):
    import asynckb
    conn = None
    try:
        conn = await asynckb.connect(database=database, **{
            key: value for key, value in kwargs.items()
            if key in ('host', 'port', 'user', 'password')})
        return _detected(await conn.fetchval('SHOW database_mode'))
    except Exception as exc:
        raise ModeDetectionError('could not detect Kingbase instance mode') from exc
    finally:
        if conn is not None:
            await conn.close()


def connect(url, *, mode=None, pooled=None, **options):
    database, mode, pooled, kwargs = _parse(url, mode, pooled)
    kwargs.update(options)
    if mode is None:
        mode = _probe_sync(database, kwargs)
    return create_database(database, mode=mode, pooled=pooled, **kwargs)


async def aconnect(url, *, mode=None, **options):
    database, mode, pooled, kwargs = _parse(url, mode, None)
    if pooled:
        raise ValueError('async databases own their pool; omit pooled=true')
    kwargs.update(options)
    if mode is None:
        mode = await _probe_async(database, kwargs)
    return create_database(database, mode=mode, async_=True, **kwargs)


__all__ = ['connect', 'aconnect', 'ModeDetectionError', 'ModeMismatchError']
