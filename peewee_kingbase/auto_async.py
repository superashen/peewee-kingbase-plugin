"""Peewee-style asynchronous Kingbase database with deferred mode choice.

This module is imported only when the asynchronous class is requested, so
synchronous users do not need Peewee's optional greenlet bridge.
"""

from playhouse.pwasyncio import AsyncModel, await_

from .auto import _AutoModelBase, _DeferredKingbaseDatabase


class _DeferredAsyncAtomic:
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


class _DeferredAsyncModel(AsyncModel, metaclass=_AutoModelBase):
    """Resolve the proxy before Peewee checks for AsyncDatabaseMixin."""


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
            # Probe outside the lock; the selected object is installed only
            # after a successful result. No network I/O occurs in __init__.
            from .db_url import _probe_async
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
        return super().__getattr__(name)


__all__ = ['AsyncKingbaseDatabase']
