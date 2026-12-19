"""KingbaseES dialect and extension entry points for Peewee 4.2.6."""

from .playhouse.kingbase_ext import (
    KingbaseDatabase, KingbaseKeyValue, ModeNotResolvedError,
    PooledKingbaseDatabase,
    create_database)

# Keep the tool import paths published before the playhouse layout change.
# These are module aliases, not duplicate implementations or forwarding files;
# new code should use the canonical playhouse.kingbase_* paths.
from importlib import import_module as _import_module
import sys as _sys

for _tool in ('migrate', 'reflection', 'dataset', 'db_url'):
    _sys.modules[__name__ + '.' + _tool] = _import_module(
        '.playhouse.kingbase_' + _tool, __name__)


def __getattr__(name):
    if name == 'AsyncKingbaseDatabase':
        from .playhouse.kingbase_async import AsyncKingbaseDatabase
        return AsyncKingbaseDatabase
    if name in ('dataset', 'migrate', 'reflection', 'db_url', 'pwiz'):
        from importlib import import_module
        module = ('kingbase_pwiz' if name == 'pwiz' else
                  'playhouse.kingbase_' + name)
        return import_module('.' + module, __name__)
    raise AttributeError(name)


__all__ = ['create_database', 'KingbaseDatabase',
           'PooledKingbaseDatabase', 'AsyncKingbaseDatabase',
           'KingbaseKeyValue',
           'ModeNotResolvedError']
