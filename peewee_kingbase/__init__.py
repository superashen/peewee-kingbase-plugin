"""Public database factory for the standalone KingbaseES Peewee plugin."""

from .dialects._mode import normalize_mode


def create_database(database, *, mode, async_=False, pooled=False, **kwargs):
    """Create the selected adapter; no network connection is opened here."""
    mode = normalize_mode(mode)
    if async_ and pooled:
        raise ValueError('async databases already own a pool; omit pooled=True')
    if async_:
        from .playhouse.asyncio import (
            AsyncKingbaseMySQLDatabase, AsyncKingbaseOracleDatabase,
            AsyncKingbaseSQLServerDatabase)
        classes = (AsyncKingbaseMySQLDatabase, AsyncKingbaseOracleDatabase,
                   AsyncKingbaseSQLServerDatabase)
    elif pooled:
        from .playhouse.pool import (
            PooledKingbaseMySQLDatabase, PooledKingbaseOracleDatabase,
            PooledKingbaseSQLServerDatabase)
        classes = (PooledKingbaseMySQLDatabase, PooledKingbaseOracleDatabase,
                   PooledKingbaseSQLServerDatabase)
    else:
        from .dialects import (KingbaseMySQLDatabase, KingbaseOracleDatabase,
                               KingbaseSQLServerDatabase)
        classes = (KingbaseMySQLDatabase, KingbaseOracleDatabase,
                   KingbaseSQLServerDatabase)
    return dict(zip(('mysql', 'oracle', 'sqlserver'), classes))[mode](
        database, **kwargs)


from .auto import (KingbaseDatabase, ModeNotResolvedError,
                   PooledKingbaseDatabase)


def __getattr__(name):
    if name == 'AsyncKingbaseDatabase':
        from .auto_async import AsyncKingbaseDatabase
        return AsyncKingbaseDatabase
    raise AttributeError(name)

__all__ = ['create_database', 'KingbaseDatabase',
           'PooledKingbaseDatabase', 'AsyncKingbaseDatabase',
           'ModeNotResolvedError']
