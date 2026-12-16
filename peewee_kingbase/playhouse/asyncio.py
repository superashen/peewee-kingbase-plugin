"""Peewee-style asynchronous KingbaseES databases backed by asynckb.

The model bridge, per-task connection state and transaction stack are owned by
Peewee's AsyncDatabaseMixin; only the driver boundary differs here.
"""

import asyncio
import json

from peewee import (ImproperlyConfigured, IndexMetadata, OperationalError,
                    logger, unqesc)
from playhouse.pwasyncio import AsyncDatabaseMixin, AsyncModel, AsyncPgAdapter, AsyncPgAtomic
from playhouse.pwasyncio import AsyncPostgresqlConnection

from peewee_kingbase.dialects import (KingbaseMySQLDatabase,
                                     KingbaseOracleDatabase,
                                     KingbaseSQLServerDatabase)
from peewee_kingbase.dialects._oracle_impl import KingbaseOracleJSONMethods
from peewee_kingbase.dialects._sqlserver_impl import KingbaseSQLServerJSONMethods
from peewee_kingbase.dialects._mode import ModeMismatchError
from ._placeholders import translate_placeholders


# asynckb.create_pool forwards these options to asynckb.connect.  Keep the
# probe and the real pool on the same connection settings.
ASYNCKB_CONNECT_KEYS = frozenset((
    'host', 'port', 'user', 'password', 'passfile', 'service', 'servicefile',
    'ssl', 'direct_tls', 'command_timeout', 'statement_cache_size',
    'max_cached_statement_lifetime', 'max_cacheable_statement_size',
    'server_settings', 'target_session_attrs', 'krbsrvname', 'gsslib',
))


def validate_async_driver_options(options):
    """Reject conflicting options before pool creation or URL probing."""
    ssl = options.get('ssl')
    if options.get('direct_tls') and (
            not ssl or isinstance(ssl, str) and ssl.lower() == 'disable'):
        raise ImproperlyConfigured('direct_tls requires ssl')
    settings = options.get('server_settings')
    if settings is not None and (
            not isinstance(settings, dict) or
            not all(isinstance(key, str) and isinstance(value, str)
                    for key, value in settings.items())):
        raise ImproperlyConfigured('server_settings must map strings to strings')


class _KingbaseConnection(AsyncPostgresqlConnection):
    kes_mode = None

    @classmethod
    def _translate_placeholders(cls, sql, params=None):
        return translate_placeholders(sql, params=params, kes_mode=cls.kes_mode)

    async def _execute(self, sql, params=None):
        # Peewee's PostgreSQL connection translates SQL without checking the
        # argument count.  Validate before preparing on the driver connection.
        sql = self._translate_placeholders(sql, params or ())
        return await super()._execute(sql, params)

    async def execute_iter(self, sql, params=None):
        sql = self._translate_placeholders(sql, params or ())
        return await super().execute_iter(sql, params)


class _MySQLConnection(_KingbaseConnection):
    kes_mode = 'mysql'


class _OracleConnection(_KingbaseConnection):
    kes_mode = 'oracle'


class _SQLServerConnection(_KingbaseConnection):
    kes_mode = 'sqlserver'


_CONNECTION_CLASSES = {
    'mysql': _MySQLConnection,
    'oracle': _OracleConnection,
    'sqlserver': _SQLServerConnection,
}


class _AsyncJSONReader:
    def make_value_reader(self, loads):
        # These compatibility instances can return JSON as text through
        # asynckb even after registering the pg_catalog JSON codec.
        return lambda value: loads(value) if isinstance(value, (str, bytes)) else value


class _AsyncOracleJSONMethods(_AsyncJSONReader, KingbaseOracleJSONMethods):
    pass


class _AsyncSQLServerJSONMethods(_AsyncJSONReader, KingbaseSQLServerJSONMethods):
    pass


class _AsyncKingbaseMixin(AsyncDatabaseMixin):
    kes_mode = None
    # Peewee's async adapter serializes JSON values for asynckb/asyncpg.
    # The synchronous Kingbase adapter wraps them in ksycopg2.extras.Json,
    # which cannot be passed to the async driver's JSON codec.
    psycopg2_adapter = psycopg3_adapter = AsyncPgAdapter

    @property
    def Model(self):
        if not hasattr(self, '_Model'):
            class Meta:
                database = self
                schema_manager_class = self.schema_class
            self._Model = type('AsyncBaseModel', (AsyncModel,), {'Meta': Meta})
        return self._Model

    def get_binary_type(self):
        # asynckb accepts native bytes; the synchronous MySQL dialect's
        # ksycopg2.Binary wrapper must never cross this driver boundary.
        return bytes

    def __init__(self, database, **kwargs):
        self._connect_timeout = kwargs.pop('connect_timeout', 10)
        super().__init__(database, **kwargs)

    def init(self, database, **kwargs):
        self._connect_timeout = kwargs.pop(
            'connect_timeout', getattr(self, '_connect_timeout', 10))
        self._pool_size = kwargs.pop('pool_size', getattr(self, '_pool_size', 10))
        self._pool_min_size = kwargs.pop(
            'pool_min_size', getattr(self, '_pool_min_size', 1))
        self._acquire_timeout = kwargs.pop(
            'acquire_timeout', getattr(self, '_acquire_timeout', None))
        if self.kes_mode == 'mysql' and ('charset' in kwargs or
                                         'use_unicode' in kwargs):
            raise ImproperlyConfigured(
                'asynckb does not accept MySQL charset/use_unicode options')
        isolation = kwargs.pop('isolation_level', None)
        if isolation is not None:
            isolation = str(isolation).upper().replace('_', ' ')
            if isolation not in ('READ COMMITTED', 'REPEATABLE READ',
                                 'SERIALIZABLE', 'READ UNCOMMITTED'):
                raise ValueError('Unsupported async isolation_level: %r' %
                                 isolation)
        self._async_isolation_level = isolation
        super().init(database, **kwargs)

    def _catalog_indexes(self, table, schema=None, include_sql=False):
        # The Kingbase async driver decodes a bound pg_class.relkind CHAR as
        # BYTEA on these instances.  Keep the constant in SQL; bind only the
        # actual identifiers.  This is otherwise Peewee's PostgreSQL query.
        query = """
            SELECT i.relname, idxs.indexdef, idx.indisunique,
                ARRAY(SELECT pg_get_indexdef(idx.indexrelid, k + 1, TRUE)
                      FROM generate_subscripts(idx.indkey, 1) AS k ORDER BY k)
            FROM pg_catalog.pg_class AS t
            JOIN pg_catalog.pg_namespace AS n ON t.relnamespace = n.oid
            JOIN pg_catalog.pg_index AS idx ON t.oid = idx.indrelid
            JOIN pg_catalog.pg_class AS i ON idx.indexrelid = i.oid
            JOIN pg_catalog.pg_indexes AS idxs ON (
                idxs.tablename = t.relname AND idxs.indexname = i.relname
                AND idxs.schemaname = n.nspname)
            WHERE t.relname = %s AND t.relkind = 'r' AND n.nspname = %s
            ORDER BY idx.indisunique DESC, i.relname"""
        if self.kes_mode == 'sqlserver':
            schema = self._schema(schema)
        elif self.kes_mode == 'oracle':
            schema = ('public' if schema is None or
                      str(schema).lower() in ('public', str(self.get_current_user()).lower())
                      else schema)
        else:
            schema = self._normalize_schema_name(schema)
        cursor = self.execute_sql(query, (table, schema))
        return [IndexMetadata(name, sql if include_sql or self.kes_mode != 'mysql' else None,
                              [unqesc(col) for col in columns], unique, table)
                for name, sql, unique, columns in cursor.fetchall()]

    def get_indexes(self, table, schema=None):
        return self._catalog_indexes(table, schema)

    def _reflection_indexes(self, table, schema=None):
        return self._catalog_indexes(table, schema, include_sql=True)

    async def _init_connection(self, conn):
        if self.kes_mode == 'sqlserver':
            await conn.set_type_codec('int', encoder=str, decoder=int,
                                      schema='sys', format='text')
        for datatype in ('json', 'jsonb'):
            await conn.set_type_codec(datatype, encoder=json.dumps,
                                      decoder=json.loads, schema='pg_catalog')

    async def _setup_connection(self, conn):
        # asynckb resets session settings on pool release.  Setup runs on
        # *every* borrow, whereas init runs only for new physical connections.
        if self._async_isolation_level:
            await conn.execute(
                'SET SESSION CHARACTERISTICS AS TRANSACTION '
                'ISOLATION LEVEL %s' % self._async_isolation_level)
        if self.kes_mode == 'sqlserver':
            await conn.execute('SET arithabort ON')

    async def _create_pool_async(self):
        # MySQLDatabase contributes these two defaults even though the wire
        # driver is PostgreSQL-compatible. Reject every other unknown option
        # rather than silently accepting a configuration that cannot work.
        inherited = {'charset', 'use_unicode'} if self.kes_mode == 'mysql' else set()
        unknown = set(self.connect_params) - ASYNCKB_CONNECT_KEYS - inherited
        if unknown:
            raise ImproperlyConfigured(
                'Unsupported asynckb connection option(s): %s' %
                ', '.join(sorted(unknown)))
        validate_async_driver_options(self.connect_params)
        try:
            import asynckb
        except ImportError as exc:
            raise ImproperlyConfigured('asynckb is required for async use') from exc
        kwargs = {key: value for key, value in self.connect_params.items()
                  if key in ASYNCKB_CONNECT_KEYS and value is not None}
        if self._connect_timeout is not None:
            kwargs['timeout'] = self._connect_timeout
        return await asynckb.create_pool(
            database=self.database, min_size=self._pool_min_size,
            max_size=self._pool_size, kes_mode=self.kes_mode,
            init=self._init_connection, setup=self._setup_connection,
            **kwargs)

    async def _pool_acquire(self):
        try:
            raw = await asyncio.wait_for(self._pool.acquire(),
                                         timeout=self._acquire_timeout)
        except asyncio.TimeoutError as exc:
            raise OperationalError('timed out acquiring Kingbase connection') from exc
        try:
            actual = (await raw.fetchval('SHOW database_mode'))
            actual = str(actual).lower().strip() if actual is not None else None
            if actual != self.kes_mode:
                raise ModeMismatchError('selected mode %r does not match instance mode %r' %
                                        (self.kes_mode, actual))
            return _CONNECTION_CLASSES[self.kes_mode](raw)
        except BaseException:
            await self._pool.release(raw)
            raise

    async def _pool_release(self, conn):
        if conn and conn.conn:
            raw = conn.conn
            top_xact = getattr(raw, '_top_xact', None)
            try:
                if top_xact is not None:
                    await top_xact.rollback()
                elif raw.is_in_transaction():
                    await raw.execute('ROLLBACK')
            except Exception:
                # Preserve the business exception being unwound, as Peewee's
                # AsyncPostgresqlDatabase does; still return the pool slot.
                logger.warning('Error rolling back connection', exc_info=True)
            finally:
                await self._pool.release(raw)

    async def _pool_close(self):
        await self._pool.close()

    def atomic(self, *args, **kwargs):
        return AsyncPgAtomic(self, *args, **kwargs)

    transaction = atomic
    savepoint = atomic


class AsyncKingbaseMySQLDatabase(_AsyncKingbaseMixin, KingbaseMySQLDatabase):
    kes_mode = 'mysql'


class AsyncKingbaseOracleDatabase(_AsyncKingbaseMixin, KingbaseOracleDatabase):
    kes_mode = 'oracle'
    json_methods = _AsyncOracleJSONMethods

    async def iterate(self, query, buffer_size=None):
        # Peewee's iterate() compiles query.sql() directly and never calls the
        # database execute() hook. Apply the same Oracle INNER JOIN guard used
        # by list()/query.execute(), leaving LEFT JOIN and the source untouched.
        prepared = self._prepare_nullable_inner_join(query)
        async for row in super().iterate(prepared, buffer_size=buffer_size):
            yield row


class AsyncKingbaseSQLServerDatabase(_AsyncKingbaseMixin,
                                     KingbaseSQLServerDatabase):
    kes_mode = 'sqlserver'
    json_methods = _AsyncSQLServerJSONMethods


__all__ = ['AsyncKingbaseMySQLDatabase', 'AsyncKingbaseOracleDatabase',
           'AsyncKingbaseSQLServerDatabase']
