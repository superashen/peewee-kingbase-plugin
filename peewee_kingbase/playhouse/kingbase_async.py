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

from peewee_kingbase.playhouse.dialects import (KingbaseMySQLDatabase,
                                     KingbaseOracleDatabase,
                                     KingbaseSQLServerDatabase)
from peewee_kingbase.playhouse.dialects.oracle import KingbaseOracleJSONMethods
from peewee_kingbase.playhouse.dialects.sqlserver import KingbaseSQLServerJSONMethods
from .kingbase_base import ModeMismatchError
import re
_DOLLAR_QUOTE = re.compile(r"\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$")


def translate_placeholders(sql, params=None, kes_mode=None):
    """仅转换 SQL 代码区的 DB-API 占位符，保留字面量与注释。

    直接调用时可不传 params，用于查看转换结果；执行入口会传入实际
    参数并校验数量，避免把原生 SQL 中的非绑定文本误当作参数。
    注释语法按目标模式识别：MySQL 模式中的 # 可紧邻代码；
    #>、#>>、#- 则是可执行运算符，不开启行注释。
    """
    output = []
    index = count = 0
    native_placeholders = False
    length = len(sql)
    paired = {'[': ']', '{': '}', '(': ')', '<': '>'}
    while index < length:
        char = sql[index]

        # Oracle q'[...]' 字面量也可能包含 %s。
        if (char in 'qQ' and index + 2 < length and
                sql[index + 1] == "'" and
                (index == 0 or not (sql[index - 1].isalnum() or
                                    sql[index - 1] == '_'))):
            delimiter = sql[index + 2]
            closing = paired.get(delimiter, delimiter) + "'"
            end = sql.find(closing, index + 3)
            if end < 0:
                raise ValueError('Unterminated Oracle quoted SQL literal.')
            end += len(closing)
            output.append(sql[index:end])
            index = end
            continue

        if char in ("'", '"', '`'):
            start = index
            quote = char
            # Standard SQL strings use doubled quotes. Only E'...' explicitly
            # enables backslash escaping on the supported Kingbase instances.
            escaped = quote == "'" and (
                start > 0 and sql[start - 1] in 'eE' and
                (start == 1 or not (sql[start - 2].isalnum() or
                                    sql[start - 2] == '_')))
            index += 1
            while index < length:
                if escaped and sql[index] == '\\':
                    index += 2
                elif sql[index] == quote:
                    if index + 1 < length and sql[index + 1] == quote:
                        index += 2
                    else:
                        index += 1
                        break
                else:
                    index += 1
            else:
                raise ValueError('Unterminated SQL quoted value or identifier.')
            output.append(sql[start:index])
            continue

        if kes_mode == 'sqlserver' and char == '[':
            # T-SQL identifiers escape a closing bracket as ]].  A marker in
            # the identifier is text, not a bound parameter.
            start = index
            index += 1
            while index < length:
                if sql[index] == ']':
                    if index + 1 < length and sql[index + 1] == ']':
                        index += 2
                    else:
                        index += 1
                        break
                else:
                    index += 1
            else:
                raise ValueError('Unterminated SQL bracketed identifier.')
            output.append(sql[start:index])
            continue

        if (sql.startswith('--', index) or
                (kes_mode == 'mysql' and char == '#' and
                 not sql.startswith(('#>', '#-'), index))):
            end = sql.find('\n', index)
            if end < 0:
                output.append(sql[index:])
                break
            output.append(sql[index:end + 1])
            index = end + 1
            continue

        if sql.startswith('/*', index):
            start = index
            index += 2
            depth = 1
            while index < length and depth:
                if sql.startswith('/*', index):
                    depth += 1
                    index += 2
                elif sql.startswith('*/', index):
                    depth -= 1
                    index += 2
                else:
                    index += 1
            if depth:
                raise ValueError('Unterminated SQL block comment.')
            output.append(sql[start:index])
            continue

        if char == '$':
            match = _DOLLAR_QUOTE.match(sql, index)
            if match:
                delimiter = match.group()
                end = sql.find(delimiter, match.end())
                if end < 0:
                    raise ValueError('Unterminated dollar-quoted SQL literal.')
                end += len(delimiter)
                output.append(sql[index:end])
                index = end
                continue
            if index + 1 < length and sql[index + 1].isdigit():
                end = index + 2
                while end < length and sql[end].isdigit():
                    end += 1
                native_placeholders = True
                output.append(sql[index:end])
                index = end
                continue

        if sql.startswith('%%', index):
            output.append('%')
            index += 2
        elif sql.startswith('%s', index):
            count += 1
            output.append('$%d' % count)
            index += 2
        else:
            output.append(char)
            index += 1

    if count and native_placeholders:
        raise ValueError('Mixed SQL placeholder styles are not supported.')
    if params is not None and not native_placeholders and count != len(params):
        raise ValueError('SQL placeholder count does not match bound parameters.')
    return ''.join(output)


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
        # asynckb owns the SQL Server sys.* codecs, including sys.int.  A
        # second plugin registration would override the driver's behavior.
        await conn.set_type_codec('json', encoder=json.dumps,
                                  decoder=json.loads, schema='pg_catalog')
        # Peewee's BinaryJSONField binds a pre-serialized JSON string.  The
        # JSONB codec must pass it through; encoding it again stores a JSON
        # string instead of the original object/array.  Direct Python values
        # still need normal JSON serialization.
        await conn.set_type_codec(
            'jsonb',
            encoder=lambda value: (value if isinstance(value, str)
                                   else json.dumps(value)),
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



from peewee import _callable_context_manager
from playhouse.pwasyncio import await_
from .kingbase_ext import _AutoModelBase, _DeferredKingbaseDatabase


class _DeferredAsyncAtomic(_callable_context_manager):
    def __init__(self, database, method, args, kwargs):
        self.database, self.method = database, method
        self.args, self.kwargs = args, kwargs
        self._context = None

    async def __aenter__(self):
        await self.database.aconnect()
        self._context = getattr(self.database.obj, self.method)(
            *self.args, **self.kwargs)
        return await self._context.__aenter__()

    async def __aexit__(self, *args):
        return await self._context.__aexit__(*args)

    def __enter__(self):
        # This path is used by Peewee's synchronous model methods inside
        # greenlet_spawn(), including AsyncModel.aget_or_create().
        self.database.connect()
        self._context = getattr(self.database.obj, self.method)(
            *self.args, **self.kwargs)
        return self._context.__enter__()

    def __exit__(self, *args):
        return self._context.__exit__(*args)


class _DeferredAsyncModel(AsyncModel, metaclass=_AutoModelBase):
    """Resolve the proxy before Peewee checks for AsyncDatabaseMixin."""

    @classmethod
    def create_table(cls, *args, **kwargs):
        cls._meta.database.connect()
        return super().create_table(*args, **kwargs)


def _async_model_classmethod(name):
    async def call(cls, *args, **kwargs):
        await cls._meta.database.aconnect()
        return await getattr(super(_DeferredAsyncModel, cls), name)(
            *args, **kwargs)
    return classmethod(call)


def _async_model_method(name):
    async def call(self, *args, **kwargs):
        await self._meta.database.aconnect()
        return await getattr(super(_DeferredAsyncModel, self), name)(
            *args, **kwargs)
    return call


for _method in ('acreate', 'aget', 'aget_or_none', 'aget_by_id',
                'aget_or_create', 'aset_by_id', 'adelete_by_id',
                'abulk_create', 'abulk_update'):
    setattr(_DeferredAsyncModel, _method, _async_model_classmethod(_method))
for _method in ('asave', 'adelete_instance', 'afetch'):
    setattr(_DeferredAsyncModel, _method, _async_model_method(_method))


class AsyncKingbaseDatabase(_DeferredKingbaseDatabase):
    """Async database whose constructor never performs network I/O."""

    _async = True

    def __init__(self, database, **kwargs):
        super().__init__(database, **kwargs)
        self._async_resolve_lock = asyncio.Lock()

    def connect(self):
        # Match AsyncDatabaseMixin: synchronous entry is usable only inside
        # Peewee's greenlet bridge, and mode detection stays asynchronous.
        return await_(self.aconnect())

    def close(self):
        return await_(self.aclose())

    async def __aenter__(self):
        await self.aconnect()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.aclose()

    def __enter__(self):
        self.connect()
        return self.obj.__enter__()

    def __exit__(self, *args):
        return self.obj.__exit__(*args)

    @property
    def Model(self):
        try:
            return object.__getattribute__(self, '_Model')
        except AttributeError:
            class Meta:
                database = self
            model = type('AsyncBaseModel', (_DeferredAsyncModel,),
                         {'Meta': Meta})
            self._Model = model
            return model

    async def aconnect(self):
        if self.obj is None:
            async with self._async_resolve_lock:
                if self.obj is None:
                    from .kingbase_db_url import _probe_async
                    mode = await _probe_async(self.database, self._options)
                    with self._resolve_lock:
                        if self.obj is None:
                            self._activate(mode)
        return await self.obj.aconnect()

    async def aclose(self):
        if self.obj is not None:
            return await self.obj.aclose()

    async def close_pool(self):
        if self.obj is not None:
            return await self.obj.close_pool()

    def atomic(self, *args, **kwargs):
        return _DeferredAsyncAtomic(self, 'atomic', args, kwargs)

    def transaction(self, *args, **kwargs):
        return _DeferredAsyncAtomic(self, 'transaction', args, kwargs)

    def savepoint(self, *args, **kwargs):
        return _DeferredAsyncAtomic(self, 'savepoint', args, kwargs)

    def __getattr__(self, name):
        if self.obj is not None:
            return getattr(self.obj, name)
        if name == 'iterate':
            async def iterate(*args, **kwargs):
                await self.aconnect()
                async for row in self.obj.iterate(*args, **kwargs):
                    yield row
            return iterate
        if name in ('aexecute_sql', 'aexecute', 'acreate_tables',
                    'adrop_tables', 'run', 'get', 'first', 'list',
                    'scalar', 'count', 'exists', 'aprefetch'):
            async def call(*args, **kwargs):
                await self.aconnect()
                return await getattr(self.obj, name)(*args, **kwargs)
            return call
        if name in ('table_exists', 'get_tables', 'get_columns',
                    'get_indexes', 'get_primary_keys', 'get_foreign_keys'):
            def call(*args, **kwargs):
                self.connect()
                return getattr(self.obj, name)(*args, **kwargs)
            return call
        if name == 'truncate_table':
            self.connect()
            return self.obj.truncate_table
        return super().__getattr__(name)


__all__ = ['AsyncKingbaseMySQLDatabase', 'AsyncKingbaseOracleDatabase',
           'AsyncKingbaseSQLServerDatabase', 'AsyncKingbaseDatabase',
           'translate_placeholders']
