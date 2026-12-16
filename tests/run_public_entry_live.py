"""Disposable-table live regression for public Peewee calling conventions.

Run with the existing KINGBASE_* environment and pristine Peewee on PYTHONPATH.
Credentials are never included in output.
"""

import asyncio
import os
import traceback
from uuid import uuid4

from peewee import BlobField, IntegerField, TextField
from playhouse.pwasyncio import greenlet_spawn

from peewee_kingbase import AsyncKingbaseDatabase, KingbaseDatabase
from peewee_kingbase import create_database
from smoke_clean_peewee import settings


def name():
    return 'kbpub_' + uuid4().hex[:10]


def proxy_schema(mode):
    database, options = settings(mode)
    db = KingbaseDatabase(database, **options)
    table = name()

    class Item(db.Model):
        value = TextField()

        class Meta:
            table_name = table

    try:
        Item.create_table(safe=False)  # No prior connect or metadata lookup.
        assert isinstance(Item._schema, db.obj.schema_class)
        assert db.truncate_table is db.obj.truncate_table
        assert db.table_exists(table)
        assert table in db.get_tables()
        assert db.get_columns(table)
        assert db.get_primary_keys(table)
        assert isinstance(db.get_indexes(table), list)
        assert isinstance(db.get_foreign_keys(table), list)
        Item.create(value='first')
        assert Item.get().value == 'first'
        Item.truncate_table()
        assert Item.select().count() == 0
    finally:
        try:
            if db.obj is not None:
                Item.drop_table(safe=True)
        finally:
            db.close()


def merge_result(mode):
    database, options = settings(mode)
    db = create_database(database, mode=mode, **options)
    table = name()

    class Item(db.Model):
        id = IntegerField(primary_key=True)
        value = TextField()

        class Meta:
            table_name = table

    try:
        db.connect()
        Item.create_table(safe=False)
        single = Item.replace(id=1, value='one').on_conflict(
            'REPLACE', conflict_target=[Item.id]).execute()
        if mode == 'sqlserver':
            assert single == 1, single
        else:
            assert isinstance(single, int) and single >= 1, single
        multi = Item.replace_many([{'id': 1, 'value': 'updated'},
                                   {'id': 2, 'value': 'two'}]).on_conflict(
            'REPLACE', conflict_target=[Item.id]).execute()
        if mode == 'sqlserver':
            ids = sorted(row[0] for row in multi)
            assert ids == [1, 2], ids
        else:
            assert isinstance(multi, int) and multi >= 2, multi
        assert [(row.id, row.value) for row in Item.select().order_by(Item.id)] == [
            (1, 'updated'), (2, 'two')]
        if mode == 'sqlserver':
            rows = list(Item.replace(id=2, value='final').on_conflict(
                'REPLACE', conflict_target=[Item.id]).returning(
                Item.id, Item.value).execute())
            assert len(rows) == 1 and rows[0].value == 'final'
    finally:
        try:
            db.drop_tables([Item], safe=True)
        finally:
            db.close()


def sqlserver_datetime():
    import datetime
    database, options = settings('sqlserver')
    db = create_database(database, mode='sqlserver', **options)
    naive = datetime.datetime(2026, 1, 1, 2, 3, 4)
    aware = naive.replace(tzinfo=datetime.timezone.utc)
    try:
        db.connect()
        row = db.execute_sql('SELECT %(dt)s AS dt, %(n)s AS n',
                             {'dt': naive, 'n': 7}).fetchone()
        assert row[1] == 7
        row = db.execute_sql('SELECT %(dt)s AS dt, %(n)s AS n',
                             {'dt': aware, 'n': 8}).fetchone()
        assert row[1] == 8
    finally:
        db.close()


async def async_transactions(mode, implicit=False):
    database, options = settings(mode)
    db = AsyncKingbaseDatabase(database, **options,
                               **({} if implicit else {'mode': mode}))
    table = name()

    class Item(db.Model):
        key = TextField()

        class Meta:
            table_name = table

    try:
        await db.aconnect()
        await db.acreate_tables([Item])
        first, created = await Item.aget_or_create(key='first')
        assert created and first.key == 'first'
        same, created = await Item.aget_or_create(key='first')
        assert not created and same.id == first.id

        def sync_atomic():
            with db.atomic():
                Item.create(key='second')
            @db.atomic()
            def insert_third():
                return Item.create(key='third').key
            assert insert_third() == 'third'
            with db.transaction():
                with db.savepoint():
                    Item.create(key='nested')
            with db:
                assert Item.select().count() == 4

        await db.run(sync_atomic)
        async with db.atomic():
            await Item.acreate(key='fourth')
        assert await db.count(Item.select()) == 5
    finally:
        try:
            if db.obj is not None:
                await db.adrop_tables([Item], safe=True)
        finally:
            if db.obj is not None:
                await db.aclose()
                await db.close_pool()


async def async_binary():
    database, options = settings('mysql')
    db = create_database(database, mode='mysql', async_=True, **options)
    table = name()

    class Payload(db.Model):
        data = BlobField()

        class Meta:
            table_name = table

    try:
        await db.acreate_tables([Payload])
        row = await Payload.acreate(data=b'\x00abc')
        read = await Payload.aget_by_id(row.id)
        assert bytes(read.data) == b'\x00abc', repr(read.data)
        assert await db.run(
            lambda: db.execute_sql('SELECT 10 %% 3').fetchone()[0]) == 1
    finally:
        try:
            await db.adrop_tables([Payload], safe=True)
        finally:
            await db.aclose()
            await db.close_pool()


async def async_deferred_schema():
    database, options = settings('oracle')
    db = AsyncKingbaseDatabase(database, **options)
    table = name()

    class Item(db.Model):
        value = TextField()

        class Meta:
            table_name = table

    try:
        await greenlet_spawn(lambda: Item.create_table(safe=False))
        assert isinstance(Item._schema, db.obj.schema_class)

        def use_context():
            with db:
                Item.create(value='ok')
                assert Item.get().value == 'ok'

        await greenlet_spawn(use_context)
    finally:
        try:
            if db.obj is not None:
                await db.adrop_tables([Item], safe=True)
        finally:
            if db.obj is not None:
                await db.aclose()
                await db.close_pool()


async def async_cold_with():
    database, options = settings('oracle')
    db = AsyncKingbaseDatabase(database, **options)
    assert db.obj is None

    def use_context():
        with db:
            assert db.execute_sql('SELECT 1 FROM DUAL').fetchone()[0] == 1

    try:
        await greenlet_spawn(use_context)
        assert db.kes_mode == 'oracle'
    finally:
        if db.obj is not None:
            await db.aclose()
            await db.close_pool()


async def async_quoted_placeholders(mode):
    database, options = settings(mode)
    db = create_database(database, mode=mode, async_=True, **options)
    sql = "SELECT 'C:\\' AS path, %s AS value"
    if mode == 'oracle':
        sql += ' FROM DUAL'
    try:
        path, value = await db.run(
            lambda: db.execute_sql(sql, ('bound',)).fetchone())
        assert path == 'C:\\' and value == 'bound', (path, value)
    finally:
        await db.aclose()
        await db.close_pool()


async def main():
    cases = []
    for mode in ('mysql', 'oracle', 'sqlserver'):
        cases.append((mode + ':proxy-schema', lambda m=mode: proxy_schema(m)))
    for mode in ('oracle', 'sqlserver'):
        cases.append((mode + ':merge-result', lambda m=mode: merge_result(m)))
    cases.append(('sqlserver:datetime', sqlserver_datetime))
    for mode in ('mysql', 'oracle', 'sqlserver'):
        cases.append((mode + ':async-transaction',
                      lambda m=mode: async_transactions(m)))
    cases.extend((('oracle:async-auto',
                   lambda: async_transactions('oracle', implicit=True)),
                  ('oracle:async-deferred-schema', async_deferred_schema),
                  ('oracle:async-cold-with', async_cold_with),
                  ('oracle:async-quoted-placeholder',
                   lambda: async_quoted_placeholders('oracle')),
                  ('sqlserver:async-quoted-placeholder',
                   lambda: async_quoted_placeholders('sqlserver')),
                  ('mysql:async-binary', async_binary)))
    failed = []
    for label, fn in cases:
        try:
            result = fn()
            if asyncio.iscoroutine(result):
                await result
            print(label + ': PASS')
        except Exception as exc:
            details = str(exc).splitlines()[0][:180]
            for key, value in os.environ.items():
                if ('PASSWORD' in key or 'TOKEN' in key) and value:
                    details = details.replace(value, '<redacted>')
            frames = traceback.extract_tb(exc.__traceback__)
            location = ' > '.join('%s:%s' % (f.name, f.lineno)
                                  for f in frames[-3:])
            print(label + ': FAIL ' + type(exc).__name__ + ' ' +
                  details + ' [' + location + ']')
            failed.append(label)
    assert not failed, 'Failed cases: ' + ', '.join(failed)


if __name__ == '__main__':
    asyncio.run(main())
