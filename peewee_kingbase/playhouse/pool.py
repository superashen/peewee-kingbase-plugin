"""Synchronous KingbaseES connection pools for the PostgreSQL wire driver."""

from peewee_kingbase.dialects import KingbaseMySQLDatabase
from peewee_kingbase.dialects import KingbaseOracleDatabase
from peewee_kingbase.dialects import KingbaseSQLServerDatabase
from playhouse.pool import PooledDatabase


class _KingbasePoolMixin:
    """Reuse PostgreSQL-wire connections in any Kingbase compatibility mode."""

    def _is_closed(self, conn):
        return bool(conn.closed)

    def _can_reuse(self, conn):
        return not self._is_closed(conn)


class PooledKingbaseMySQLDatabase(_KingbasePoolMixin, PooledDatabase,
                                 KingbaseMySQLDatabase):
    pass


class PooledKingbaseOracleDatabase(_KingbasePoolMixin, PooledDatabase,
                                  KingbaseOracleDatabase):
    pass


class PooledKingbaseSQLServerDatabase(_KingbasePoolMixin, PooledDatabase,
                                     KingbaseSQLServerDatabase):
    pass
