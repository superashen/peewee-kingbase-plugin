"""Peewee-style asynchronous KingbaseES databases backed by asynckb.

The model bridge, per-task connection state and transaction stack are owned by
Peewee's AsyncDatabaseMixin; only the driver boundary differs here.
"""

import asyncio
import json

from peewee import ImproperlyConfigured, IndexMetadata, OperationalError, unqesc
from playhouse.pwasyncio import AsyncDatabaseMixin, AsyncPgAtomic
from playhouse.pwasyncio import AsyncPostgresqlConnection

from peewee_kingbase.dialects import (KingbaseMySQLDatabase,
                                     KingbaseOracleDatabase,
                                     KingbaseSQLServerDatabase)
from peewee_kingbase.dialects._mode import ModeMismatchError
from ._placeholders import translate_placeholders


class _KingbaseConnection(AsyncPostgresqlConnection):
    kes_mode = None

    @classmethod
    def _translate_placeholders(cls, sql):
        return translate_placeholders(sql, kes_mode=cls.kes_mode)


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


class _AsyncKingbaseMixin(AsyncDatabaseMixin):
    kes_mode = None

    def __init__(self, database, **kwargs):
        self._connect_timeout = kwargs.pop('connect_timeout', 10)
        super().__init__(database, **kwargs)

    def get_indexes(self, table, schema=None):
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
        schema = self._schema(schema) if self.kes_mode == 'sqlserver' else (
            schema or 'public')
        cursor = self.execute_sql(query, (table, schema))
        return [IndexMetadata(name, None if self.kes_mode == 'mysql' else sql,
                              [unqesc(col) for col in columns], unique, table)
                for name, sql, unique, columns in cursor.fetchall()]

    async def _init_connection(self, conn):
        if self.kes_mode == 'sqlserver':
            await conn.set_type_codec('int', encoder=str, decoder=int,
                                      schema='sys', format='text')
        for datatype in ('json', 'jsonb'):
            await conn.set_type_codec(datatype, encoder=json.dumps,
                                      decoder=json.loads, schema='pg_catalog')

    async def _setup_connection(self, conn):
        if self.kes_mode == 'sqlserver':
            await conn.execute('SET arithabort ON')

    async def _create_pool_async(self):
        try:
            import asynckb
        except ImportError as exc:
            raise ImproperlyConfigured('asynckb is required for async use') from exc
        kwargs = {key: self.connect_params.get(key)
                  for key in ('host', 'port', 'user', 'password')
                  if self.connect_params.get(key) is not None}
        if self._connect_timeout:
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


class AsyncKingbaseSQLServerDatabase(_AsyncKingbaseMixin,
                                     KingbaseSQLServerDatabase):
    kes_mode = 'sqlserver'


__all__ = ['AsyncKingbaseMySQLDatabase', 'AsyncKingbaseOracleDatabase',
           'AsyncKingbaseSQLServerDatabase']
