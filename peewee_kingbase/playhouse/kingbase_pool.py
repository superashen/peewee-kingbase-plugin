"""Synchronous KingbaseES connection pools for the PostgreSQL wire driver."""

from peewee_kingbase.playhouse.dialects import KingbaseMySQLDatabase
from peewee_kingbase.playhouse.dialects import KingbaseOracleDatabase
from peewee_kingbase.playhouse.dialects import KingbaseSQLServerDatabase
from playhouse.pool import PooledDatabase
from peewee_kingbase.playhouse.kingbase_base import _load_kingbase_driver


class _KingbasePoolMixin:
    """Reuse PostgreSQL-wire connections in any Kingbase compatibility mode."""

    def _is_closed(self, conn):
        return bool(conn.closed)

    def _can_reuse(self, conn):
        if self._is_closed(conn):
            return False
        # Every mode uses ksycopg2's PostgreSQL-wire transaction state. A
        # borrowed session must never inherit another request's open write.
        _, extensions, _ = _load_kingbase_driver()
        status = conn.get_transaction_status()
        if status == extensions.TRANSACTION_STATUS_UNKNOWN:
            return False
        if status != extensions.TRANSACTION_STATUS_IDLE:
            try:
                conn.rollback()
                if conn.get_transaction_status() != extensions.TRANSACTION_STATUS_IDLE:
                    # ksycopg2 rollback() is a no-op for an explicit BEGIN
                    # on an autocommit connection. End that server transaction.
                    cursor = conn.cursor()
                    try:
                        cursor.execute('ROLLBACK')
                    finally:
                        cursor.close()
                return (conn.get_transaction_status() ==
                        extensions.TRANSACTION_STATUS_IDLE)
            except Exception:
                # A session that cannot be cleaned is not safe to lend again.
                return False
        return True


class PooledKingbaseMySQLDatabase(_KingbasePoolMixin, PooledDatabase,
                                 KingbaseMySQLDatabase):
    pass


class PooledKingbaseOracleDatabase(_KingbasePoolMixin, PooledDatabase,
                                  KingbaseOracleDatabase):
    pass


class PooledKingbaseSQLServerDatabase(_KingbasePoolMixin, PooledDatabase,
                                     KingbaseSQLServerDatabase):
    pass
