"""Kingbase URL factory.  No changes to ``playhouse.db_url`` are required."""

from urllib.parse import parse_qs, unquote, urlsplit

from .kingbase_ext import create_database
from .kingbase_base import ModeMismatchError, normalize_mode


class ModeDetectionError(RuntimeError):
    """A short-lived probe could not determine the instance dialect."""


SYNC_PROBE_KEYS = frozenset((
    'host', 'hostaddr', 'port', 'user', 'password', 'passfile',
    'service', 'connect_timeout', 'sslmode', 'sslcert', 'sslkey',
    'sslrootcert', 'options', 'application_name', 'target_session_attrs',
))


def _parse(url, mode, pooled):
    parsed = urlsplit(url)
    if parsed.scheme not in ('kingbase', 'kingbase+pool'):
        raise ValueError('URL scheme must be kingbase or kingbase+pool')
    if parsed.scheme == 'kingbase+pool':
        if pooled is False:
            raise ValueError('kingbase+pool requires pooled=true')
        pooled = True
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
    kwargs = {key: (float(values[0]) if key == 'stale_timeout'
                    else int(values[0])) for key, values in query.items()}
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
    from .kingbase_base import _load_kingbase_driver
    ksycopg2, _, _ = _load_kingbase_driver()
    conn = None
    try:
        conn = ksycopg2.connect(dbname=database, **{
            key: value for key, value in kwargs.items()
            if key in SYNC_PROBE_KEYS and value is not None})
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
    from peewee import ImproperlyConfigured
    from .kingbase_async import (ASYNCKB_CONNECT_KEYS,
                                   validate_async_driver_options)
    controls = {'connect_timeout', 'pool_size', 'pool_min_size',
                'acquire_timeout', 'isolation_level'}
    unknown = set(kwargs) - ASYNCKB_CONNECT_KEYS - controls
    if unknown:
        raise ImproperlyConfigured(
            'Unsupported asynckb connection option(s): %s' %
            ', '.join(sorted(unknown)))
    validate_async_driver_options(kwargs)
    try:
        import asynckb
    except ImportError as exc:
        raise ImproperlyConfigured('asynckb is required for async use') from exc
    conn = None
    try:
        connect_kwargs = {
            key: value for key, value in kwargs.items()
            if key in ASYNCKB_CONNECT_KEYS and value is not None}
        if kwargs.get('connect_timeout') is not None:
            connect_kwargs['timeout'] = kwargs['connect_timeout']
        conn = await asynckb.connect(database=database, **connect_kwargs)
        return _detected(await conn.fetchval('SHOW database_mode'))
    except Exception as exc:
        raise ModeDetectionError('could not detect Kingbase instance mode') from exc
    finally:
        if conn is not None:
            await conn.close()


def connect(url, *, mode=None, pooled=None, **options):
    database, mode, pooled, kwargs = _parse(url, mode, pooled)
    kwargs.update(options)
    if not pooled and any(key in kwargs for key in
                          ('max_connections', 'stale_timeout')):
        raise ValueError('max_connections and stale_timeout require pooling')
    if any(key in kwargs for key in ('pool_size', 'pool_min_size')):
        raise ValueError('pool_size and pool_min_size are async pool options')
    if mode is None:
        mode = _probe_sync(database, kwargs)
    return create_database(database, mode=mode, pooled=pooled, **kwargs)


async def aconnect(url, *, mode=None, **options):
    database, mode, pooled, kwargs = _parse(url, mode, None)
    if pooled:
        raise ValueError('async databases own their pool; omit pooled=true')
    kwargs.update(options)
    if any(key in kwargs for key in ('max_connections', 'stale_timeout')):
        raise ValueError('max_connections and stale_timeout are sync pool options')
    if mode is None:
        mode = await _probe_async(database, kwargs)
    return create_database(database, mode=mode, async_=True, **kwargs)


def _native_sync_factory(database, **options):
    """Constructor called by Peewee's synchronous db_url.connect()."""
    from .kingbase_ext import KingbaseDatabase, PooledKingbaseDatabase
    pooled = options.pop('pooled', False)
    if not isinstance(pooled, bool):
        raise ValueError('pooled must be true or false')
    cls = PooledKingbaseDatabase if pooled else KingbaseDatabase
    return cls(database, **options)


def _native_pool_factory(database, **options):
    from .kingbase_ext import PooledKingbaseDatabase
    pooled = options.pop('pooled', True)
    if pooled is not True:
        raise ValueError('kingbase+pool requires pooled=true')
    return PooledKingbaseDatabase(database, **options)


def register_database(*, replace=False):
    """Opt in to Peewee's native synchronous URL factory.

    Peewee's URL registry is process-global, so merely importing this plugin
    must not change it. Existing registrations are never replaced silently.
    The plugin's async aconnect() remains the asynchronous URL entrypoint.
    """
    from playhouse import db_url as peewee_db_url
    entries = {'kingbase': _native_sync_factory,
               'kingbase+pool': _native_pool_factory}
    if not replace:
        conflicts = [name for name, factory in entries.items()
                     if name in peewee_db_url.schemes and
                     peewee_db_url.schemes[name] is not factory]
        if conflicts:
            raise ValueError('URL scheme already registered: %s' %
                             ', '.join(conflicts))
    for name, factory in entries.items():
        peewee_db_url.register_database(factory, name)


__all__ = ['connect', 'aconnect', 'register_database',
           'ModeDetectionError', 'ModeMismatchError']
