"""Live smoke for Peewee-style constructors with deferred mode selection."""

import asyncio
import os
from pathlib import Path
from uuid import uuid4

import peewee
from peewee import AutoField, CharField, InterfaceError, TextField

from peewee_kingbase import (AsyncKingbaseDatabase, KingbaseDatabase,
                            ModeNotResolvedError, PooledKingbaseDatabase)
from peewee_kingbase.playhouse.kingbase_base import ModeMismatchError
from peewee_kingbase.playhouse.kingbase_dataset import DataSet
from peewee_kingbase.playhouse.kingbase_migrate import SchemaMigrator
from peewee_kingbase.playhouse.kingbase_reflection import Introspector


def settings(mode):
    prefix = 'KINGBASE_' + mode.upper()
    return (
        os.getenv(prefix + '_ADMIN_DB') or os.environ['KINGBASE_DB'],
        dict(host=os.getenv(prefix + '_HOST') or os.environ['KINGBASE_HOST'],
             port=int(os.environ[prefix + '_PORT']),
             user=os.getenv(prefix + '_USER') or os.environ['KINGBASE_USER'],
             password=(os.getenv(prefix + '_PASSWORD') or
                       os.environ['KINGBASE_PASSWORD'])))


def item_model(db, table):
    class Item(db.Model):
        id = AutoField()
        value = TextField()

        class Meta:
            table_name = table

    return Item


def assert_unresolved(query):
    try:
        query.sql()
    except ModeNotResolvedError:
        pass
    else:
        raise AssertionError('query.sql() compiled before mode resolution')


def sync_case(mode, cls):
    database, options = settings(mode)
    if cls is PooledKingbaseDatabase:
        options['max_connections'] = 2
    db = cls(database, **options)
    item = item_model(db, 'kbauto_' + uuid4().hex[:10])
    class PlainItem(peewee.Model):
        value = TextField()

        class Meta:
            database = db
            table_name = 'kbauto_' + uuid4().hex[:10]
    assert db.obj is None
    assert_unresolved(item.select())
    try:
        # This path exercises Model.create_table() before explicit connect().
        item.create_table()
        assert db.kes_mode == mode
        item.create(value='one')
        assert item.select().count() == 1
        assert item.get_by_id(1).value == 'one'
        assert type(PlainItem._schema) is db.obj.schema_class
        PlainItem.create_table()
        try:
            PlainItem.create(value='plain')
            assert PlainItem.select().count() == 1
        finally:
            PlainItem.drop_table(safe=True)
        assert item.select().sql()[0]
        assert SchemaMigrator.from_database(db).database is db.obj
        assert item._meta.table_name in Introspector.from_database(
            db).introspect().model_names
        assert DataSet(db)._database is db.obj
        late = item_model(db, 'kbauto_' + uuid4().hex[:10])
        assert type(late._schema) is db.obj.schema_class
        try:
            late.create_table()
            late.create(value='late')
            assert late.select().count() == 1
        finally:
            late.drop_table(safe=True)
    finally:
        if db.obj is not None:
            try:
                item.drop_table(safe=True)
            finally:
                if not db.obj.is_closed():
                    db.close()
    print(mode, cls.__name__, 'PASS')

    explicit = cls(database, mode=mode, **options)
    assert explicit.obj is not None and explicit.obj.is_closed()
    assert item_model(explicit, 'kbauto_compile').select().sql()[0]
    explicit.connect()
    explicit.close()
    class BoundItem(peewee.Model):
        code = CharField(max_length=24, unique=True)

        class Meta:
            database = explicit
            table_name = 'kbauto_bound_' + uuid4().hex[:10]
    explicit.bind([BoundItem])
    assert type(BoundItem._schema) is explicit.obj.schema_class
    with explicit.connection_context():
        try:
            BoundItem.create_table(safe=False)
            BoundItem.create(code='P1')
            assert BoundItem.get(BoundItem.code == 'P1').code == 'P1'
        finally:
            BoundItem.drop_table(safe=True)
    assert explicit.is_closed()
    wrong = 'oracle' if mode != 'oracle' else 'mysql'
    mismatch = cls(database, mode=wrong, **options)
    try:
        mismatch.connect()
    except ModeMismatchError:
        pass
    else:
        raise AssertionError('explicit wrong mode was accepted')
    finally:
        if not mismatch.obj.is_closed():
            mismatch.close()


async def async_case(mode):
    database, options = settings(mode)
    db = AsyncKingbaseDatabase(database, **options)
    item = item_model(db, 'kbauto_' + uuid4().hex[:10])
    class PlainItem(peewee.Model):
        value = TextField()

        class Meta:
            database = db
            table_name = 'kbauto_' + uuid4().hex[:10]
    assert db.obj is None
    assert_unresolved(item.select())
    try:
        async with db:
            assert not db.is_closed()
        assert db.is_closed()
        await db.acreate_tables([item])
        assert db.kes_mode == mode
        assert type(PlainItem._schema) is db.obj.schema_class
        await item.acreate(value='one')
        assert (await item.aget_by_id(1)).value == 'one'
        async with db.atomic():
            await item.acreate(value='two')
        assert [row.value async for row in db.iterate(
            item.select().order_by(item.id))] == ['one', 'two']
        reader = AsyncKingbaseDatabase(database, **options)
        reader_item = item_model(reader, item._meta.table_name)
        try:
            assert [row.value async for row in reader.iterate(
                reader_item.select().order_by(reader_item.id))] == [
                    'one', 'two']
        finally:
            await reader.close_pool()
        late = item_model(db, 'kbauto_' + uuid4().hex[:10])
        assert type(late._schema) is db.obj.schema_class
        try:
            await db.acreate_tables([late])
            await late.acreate(value='late')
            assert await db.count(late.select()) == 1
        finally:
            await db.adrop_tables([late], safe=True)
    finally:
        if db.obj is not None:
            try:
                await db.adrop_tables([item], safe=True)
            finally:
                await db.close_pool()
    print(mode, AsyncKingbaseDatabase.__name__, 'PASS')

    explicit = AsyncKingbaseDatabase(database, mode=mode, **options)
    assert explicit.obj is not None and explicit.obj._pool is None
    assert item_model(explicit, 'kbauto_compile').select().sql()[0]
    try:
        await explicit.aconnect()
    finally:
        await explicit.close_pool()
    wrong = 'oracle' if mode != 'oracle' else 'mysql'
    mismatch = AsyncKingbaseDatabase(database, mode=wrong, **options)
    try:
        await mismatch.aconnect()
    except InterfaceError as exc:
        assert 'does not match' in str(exc)
    else:
        raise AssertionError('explicit async wrong mode was accepted')
    finally:
        await mismatch.close_pool()

    first_atomic = AsyncKingbaseDatabase(database, **options)
    try:
        async with first_atomic.atomic():
            assert (await first_atomic.run(lambda: first_atomic.execute_sql(
                'SELECT 1').fetchone()))[0] == 1
    finally:
        await first_atomic.close_pool()

    bridge = AsyncKingbaseDatabase(database, **options)
    try:
        await bridge.run(bridge.connect)
        assert bridge.kes_mode == mode and not bridge.is_closed()
        await bridge.run(bridge.close)
        assert bridge.is_closed()
    finally:
        await bridge.close_pool()


async def main():
    expected = Path(os.environ['PEEWEE_CLEAN_SOURCE']).resolve() / 'peewee.py'
    assert Path(peewee.__file__).resolve() == expected
    for mode in ('mysql', 'oracle', 'sqlserver'):
        sync_case(mode, KingbaseDatabase)
        sync_case(mode, PooledKingbaseDatabase)
        await async_case(mode)


if __name__ == '__main__':
    asyncio.run(main())
