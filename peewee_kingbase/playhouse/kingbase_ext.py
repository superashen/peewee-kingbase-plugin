"""Deferred dialect selection for Peewee-style database constructors.

Peewee's DatabaseProxy preserves model field hooks until a concrete database
is selected.  This matters for fields whose converters are chosen at bind
time: choosing a placeholder SQL dialect would silently change their values.
"""

import threading

from peewee import DatabaseProxy, Model, ModelBase, SchemaManager
from playhouse.kv import KeyValue as PeeweeKeyValue
from .kingbase_base import normalize_mode


class ModeNotResolvedError(RuntimeError):
    """SQL cannot be compiled before an implicit database mode is known."""


class _AutoModelBase(ModelBase):
    def __new__(mcls, name, bases, attrs, **kwargs):
        model = super().__new__(mcls, name, bases, attrs, **kwargs)
        database = getattr(model._meta, 'database', None)
        if getattr(database, '_is_kingbase_deferred', False):
            # Preserve any application-supplied schema manager. A model
            # defined after the first connection still gets the right mode.
            model._kingbase_auto_schema = type(model._schema) is SchemaManager
            if model._kingbase_auto_schema and database.obj is not None:
                model._schema = database.obj.schema_class(
                    model, database=database.obj)
        return model


class _DeferredModel(Model, metaclass=_AutoModelBase):
    @classmethod
    def create_table(cls, *args, **kwargs):
        # safe=False skips Peewee's table_exists() probe. Resolve before its
        # schema manager builds DDL so the selected dialect owns the SQL.
        cls._meta.database._resolve_sync()
        return super().create_table(*args, **kwargs)


def _bound_models(proxy):
    pending = [Model]
    seen = set()
    while pending:
        base = pending.pop()
        for model in base.__subclasses__():
            if model in seen:
                continue
            seen.add(model)
            pending.append(model)
            if getattr(getattr(model, '_meta', None), 'database', None) is proxy:
                yield model


class _DeferredKingbaseDatabase(DatabaseProxy):
    __slots__ = ('_database_name', '_options', '_selected_mode', '_resolve_lock')
    _pooled = False
    _async = False
    _is_kingbase_deferred = True

    # Proxy restricts assignment to its own slots. These subclasses add only
    # constructor state; the concrete Peewee database owns connection state.
    __setattr__ = object.__setattr__

    def __init__(self, database, **kwargs):
        mode = kwargs.pop('mode', None)
        super().__init__()
        self._database_name = database
        self._options = kwargs
        self._selected_mode = None
        self._resolve_lock = threading.RLock()
        if mode is not None:
            self._activate(normalize_mode(mode))

    @property
    def database(self):
        return self._database_name

    @property
    def kes_mode(self):
        return self._selected_mode

    @property
    def Model(self):
        try:
            return object.__getattribute__(self, '_Model')
        except AttributeError:
            class Meta:
                database = self
            model = type('BaseModel', (_DeferredModel,), {'Meta': Meta})
            self._Model = model
            return model

    def _activate(self, mode):
        concrete = create_database(self.database, mode=mode,
                                   pooled=self._pooled, async_=self._async,
                                   **self._options)
        # Models created before the probe used Peewee's neutral SchemaManager,
        # including the standard ``class Item(Model): Meta.database = db``
        # style. Preserve any application-supplied schema manager.
        for model in _bound_models(self):
            if type(model._schema) is SchemaManager:
                model._schema = concrete.schema_class(model, database=concrete)
        # Proxy callbacks select field converters. Publish the concrete
        # database only after model schema managers are ready.
        self.initialize(concrete)
        self._selected_mode = mode
        return concrete

    def __getattr__(self, name):
        if self.obj is not None:
            return getattr(self.obj, name)
        if name in ('get_sql_context', 'get_context_options',
                    'conflict_statement', 'conflict_update'):
            raise ModeNotResolvedError(
                'Kingbase mode is unknown; connect before compiling SQL, '
                'or use create_database(..., mode=...) for offline SQL.')
        if not self._async and name in ('safe_create_index',
                                        'safe_drop_index', 'truncate_table'):
            return getattr(self._resolve_sync(), name)
        if not self._async and name in (
                'execute', 'execute_sql', 'cursor', 'connection',
                'create_tables', 'drop_tables', 'bind', 'bind_ctx',
                'table_exists', 'get_tables', 'get_columns', 'get_indexes',
                'get_primary_keys', 'get_foreign_keys'):
            def call(*args, **kwargs):
                self._resolve_sync()
                return getattr(self.obj, name)(*args, **kwargs)
            return call
        raise AttributeError('Kingbase mode is unresolved: %s' % name)

    def _resolve_sync(self):
        if self.obj is not None:
            return self.obj
        with self._resolve_lock:
            if self.obj is None:
                from .kingbase_db_url import _probe_sync
                mode = _probe_sync(self.database, self._options)
                return self._activate(mode)
        return self.obj

    def connect(self, reuse_if_open=False):
        return self._resolve_sync().connect(reuse_if_open=reuse_if_open)

    def is_closed(self):
        # Peewee's ConnectionContext checks this before calling connect().
        # An unresolved proxy has no open physical connection yet.
        return self.obj is None or self.obj.is_closed()

    def close(self):
        return self.obj.close() if self.obj is not None else False

    def bind(self, models, bind_refs=True, bind_backrefs=True):
        # Keep Peewee's Database.bind() contract. ModelBase does not consult
        # the database's schema_class when a plain Model declares
        # Meta.database, so the explicit bind also installs the selected
        # dialect schema manager once the mode is known.
        models = tuple(models)
        for model in models:
            model.bind(self, bind_refs=bind_refs,
                       bind_backrefs=bind_backrefs)
        if self.obj is not None:
            for model in _bound_models(self):
                if type(model._schema) is SchemaManager:
                    model._schema = self.obj.schema_class(
                        model, database=self.obj)

    def atomic(self, *args, **kwargs):
        return self._resolve_sync().atomic(*args, **kwargs)

    def transaction(self, *args, **kwargs):
        return self._resolve_sync().transaction(*args, **kwargs)

    def savepoint(self, *args, **kwargs):
        return self._resolve_sync().savepoint(*args, **kwargs)

    def __enter__(self):
        self._resolve_sync()
        return self.obj.__enter__()

    def __exit__(self, *args):
        return self.obj.__exit__(*args)


class KingbaseDatabase(_DeferredKingbaseDatabase):
    """Synchronous database selecting its dialect on first connection."""


class PooledKingbaseDatabase(_DeferredKingbaseDatabase):
    """Synchronous connection pool selecting its dialect on first use."""

    _pooled = True


class KingbaseKeyValue(PeeweeKeyValue):
    """Construct Peewee's KeyValue with the selected KES write strategy.

    ``playhouse.kv`` selects its upsert path with a PostgreSQL ``isinstance``
    check. Our dialects intentionally do not claim that class identity, so
    this plugin entry chooses explicit conflict targets for quoted modes.
    """

    def __init__(self, *args, **kwargs):
        from .dialects import (KingbaseOracleDatabase,
                               KingbaseSQLServerDatabase)
        super().__init__(*args, **kwargs)
        database = self._database
        database = getattr(database, 'obj', None) or database
        if isinstance(database, (KingbaseOracleDatabase,
                                 KingbaseSQLServerDatabase)):
            self.upsert = self._postgres_upsert
            self.update = self._postgres_update


def create_database(database, *, mode, async_=False, pooled=False, **kwargs):
    """Create the selected adapter; no network connection is opened here."""
    mode = normalize_mode(mode)
    if async_ and pooled:
        raise ValueError('async databases already own a pool; omit pooled=True')
    if async_:
        from .kingbase_async import (
            AsyncKingbaseMySQLDatabase, AsyncKingbaseOracleDatabase,
            AsyncKingbaseSQLServerDatabase)
        classes = (AsyncKingbaseMySQLDatabase, AsyncKingbaseOracleDatabase,
                   AsyncKingbaseSQLServerDatabase)
    elif pooled:
        from .kingbase_pool import (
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


__all__ = ['create_database', 'KingbaseDatabase', 'KingbaseKeyValue',
           'PooledKingbaseDatabase', 'AsyncKingbaseDatabase',
           'ModeNotResolvedError']


def __getattr__(name):
    if name == 'AsyncKingbaseDatabase':
        from .kingbase_async import AsyncKingbaseDatabase
        return AsyncKingbaseDatabase
    raise AttributeError(name)
