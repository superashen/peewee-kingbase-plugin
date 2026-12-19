"""Focused live checks missing from the existing Issue #34 test plan.

Uses random tables in the configured test databases and removes them on exit.
The three outcomes are kept separate so an unsupported server feature is not
silently reported as a passing plugin test.
"""

import asyncio
import datetime
import decimal
import json
import traceback
from unittest.mock import patch
from uuid import UUID, uuid4

from peewee import DatabaseError, Field, IntegerField, JSONField, TextField
from playhouse.postgres_ext import BinaryJSONField

from peewee_kingbase import AsyncKingbaseDatabase, KingbaseDatabase
from peewee_kingbase.playhouse.kingbase_async import translate_placeholders
from smoke_clean_peewee import settings


def table_name():
    return 'kb34_' + uuid4().hex[:10]


def cold_metadata_and_context(mode):
    database, options = settings(mode)
    db = KingbaseDatabase(database, **options)
    name = table_name()

    class Item(db.Model):
        code = TextField(unique=True)

        class Meta:
            table_name = name

    try:
        assert db.obj is None
        assert not db.table_exists(name)
        assert name not in db.get_tables()
        with db:
            Item.create_table(safe=False)
            Item.create(code='first')
            assert db.get_columns(name)
            assert any(index.unique for index in db.get_indexes(name))
            assert Item.get(Item.code == 'first').code == 'first'
        assert db.is_closed()
    finally:
        if db.obj is not None:
            Item.drop_table(safe=True)
            db.close()


def ddl_error_preserves_connection(mode):
    database, options = settings(mode)
    db = KingbaseDatabase(database, mode=mode, **options)
    name = table_name()

    class Item(db.Model):
        code = TextField(unique=True)

        class Meta:
            table_name = name

    try:
        Item.create_table(safe=False)
        try:
            with db.atomic():
                db.create_tables([Item], safe=False)
        except DatabaseError:
            pass
        else:
            raise AssertionError('duplicate DDL did not raise DatabaseError')
        assert db.execute_sql('SELECT 1').fetchone()[0] == 1
        db.create_tables([Item], safe=True)
        assert db.table_exists(name)
    finally:
        Item.drop_table(safe=True)
        db.close()


async def async_json_raw_storage(mode, binary=False, expected=None):
    database, options = settings(mode)
    db = AsyncKingbaseDatabase(database, mode=mode, **options)
    name = table_name()

    class Item(db.Model):
        id = IntegerField(primary_key=True)
        data = BinaryJSONField(index=False) if binary else JSONField()

        class Meta:
            table_name = name

    if expected is None:
        expected = [1, {'ok': True}] if binary else {'name': '中文', 'n': 2}
    try:
        await db.acreate_tables([Item])
        await Item.acreate(id=1, data=expected)
        row = await Item.aget_by_id(1)
        quote = '`' if mode == 'mysql' else '"'
        raw = await db.run(lambda: db.execute_sql(
            'SELECT {q}data{q}::text FROM {table} WHERE id=1'
            .format(q=quote, table=name)).fetchone())
        assert isinstance(raw[0], str), raw
        assert json.loads(raw[0]) == expected, raw[0]
        assert row.data == expected, repr(row.data)
    finally:
        if db.obj is not None:
            await db.adrop_tables([Item], safe=True)
            await db.close_pool()


async def sqlserver_async_sys_orm():
    mode = 'sqlserver'
    database, options = settings(mode)
    db = AsyncKingbaseDatabase(database, mode=mode, **options)
    name = table_name()
    values = {
        'tinyint': 7, 'smallint': -7, 'int': 42,
        'bigint': 12345678901, 'bit': False,
        'numeric': decimal.Decimal('12.34'),
        'money': decimal.Decimal('1234.56'),
        'real': 1.25, 'float': 1.25,
        'date': datetime.date(2026, 1, 2),
        'time': datetime.time(12, 34, 56),
        'datetime': datetime.datetime(2026, 1, 2, 12, 34, 56),
        'datetime2': datetime.datetime(2026, 1, 2, 12, 34, 56),
        'uniqueidentifier': UUID('12345678-1234-1234-1234-123456789abc'),
    }
    attrs = {'Meta': type('Meta', (), {'table_name': name})}
    attrs.update({'v_' + kind: type('SysField_' + kind, (Field,),
                                     {'field_type': 'numeric(10,2)'
                                      if kind == 'numeric' else kind})()
                  for kind in values})
    Item = type('Item', (db.Model,), attrs)
    try:
        await db.acreate_tables([Item])
        written = await Item.acreate(**{'v_' + key: value
                                         for key, value in values.items()})
        read = await Item.aget_by_id(written.id)
        raw = await db.run(lambda: db.execute_sql(
            'SELECT * FROM %s WHERE id=%%s' % name,
            (written.id,)).fetchone())
        assert len(raw) == len(values) + 1
        for position, (key, value) in enumerate(values.items(), start=1):
            actual = getattr(read, 'v_' + key)
            assert actual == value, (key, actual, value)
            assert isinstance(raw[position], type(value)), (key, raw[position])
            assert raw[position] == value, (key, raw[position], value)
    finally:
        if db.obj is not None:
            await db.adrop_tables([Item], safe=True)
            await db.close_pool()


async def mysql_async_trailing_backslash():
    database, options = settings('mysql')
    sync = KingbaseDatabase(database, mode='mysql', **options)
    adb = AsyncKingbaseDatabase(database, mode='mysql', **options)
    sql = "SELECT 'C:\\' AS path, %s AS value"
    try:
        sync_row = sync.execute_sql(sql, ('bound',)).fetchone()
        async_row = await adb.run(lambda: adb.execute_sql(
            sql, ('bound',)).fetchone())
        assert tuple(async_row) == tuple(sync_row)
    finally:
        if not sync.is_closed():
            sync.close()
        await adb.close_pool()


async def sqlserver_async_bracket_binding():
    database, options = settings('sqlserver')
    db = AsyncKingbaseDatabase(database, mode='sqlserver', **options)
    sql = 'SELECT %s AS [first%s], %s AS [second%%]'
    params = ('first-value', 'second-value')
    try:
        assert translate_placeholders(sql, params, kes_mode='sqlserver') == (
            'SELECT $1 AS [first%s], $2 AS [second%%]')
        row = (await db.aexecute_sql(sql, params)).fetchone()
        assert tuple(row) == params, tuple(row)
    finally:
        await db.close_pool()


async def async_cold_start_probe(mode):
    from peewee_kingbase import db_url

    database, options = settings(mode)
    db = AsyncKingbaseDatabase(database, **options)
    try:
        with patch.object(db_url, '_probe_async', wraps=db_url._probe_async) as probe:
            await asyncio.gather(*(db.aconnect() for _ in range(5)))
            assert probe.call_count == 1, probe.call_count
        assert db.kes_mode == mode
        assert await db.run(lambda: db.execute_sql(
            'SELECT 1').fetchone()[0]) == 1
    finally:
        if db.obj is not None:
            await db.close_pool()


async def main():
    outcomes = {}
    for mode in ('mysql', 'oracle', 'sqlserver'):
        for label, fn in (
                ('cold_metadata_context', cold_metadata_and_context),
                ('ddl_error_cleanup', ddl_error_preserves_connection),
                ('async_json_raw_storage',
                 lambda m: async_json_raw_storage(m, False)),
                ('async_binary_json_raw_storage',
                 lambda m: async_json_raw_storage(m, True)),
                ('async_binary_json_object_raw_storage',
                 lambda m: async_json_raw_storage(
                     m, True, {'name': '中文', 'items': [1, 2]})),
                ('async_cold_start_probe', async_cold_start_probe)):
            key = mode + ':' + label
            try:
                result = fn(mode)
                if asyncio.iscoroutine(result):
                    await result
                outcomes[key] = 'passed'
                print(key, 'PASS')
            except Exception as exc:
                outcomes[key] = 'failed'
                detail = str(exc).splitlines()
                print(key, 'FAIL', type(exc).__name__,
                      detail[0][:180] if detail else '<no message>')
                traceback.print_exc(limit=4)
    try:
        await sqlserver_async_sys_orm()
        outcomes['sqlserver:async_sys_orm_14_types'] = 'passed'
        print('sqlserver:async_sys_orm_14_types PASS')
    except Exception as exc:
        outcomes['sqlserver:async_sys_orm_14_types'] = 'failed'
        detail = str(exc).splitlines()
        print('sqlserver:async_sys_orm_14_types FAIL', type(exc).__name__,
              detail[0][:180] if detail else '<no message>')
        traceback.print_exc(limit=4)
    try:
        await mysql_async_trailing_backslash()
        outcomes['mysql:async_trailing_backslash'] = 'passed'
        print('mysql:async_trailing_backslash PASS')
    except Exception as exc:
        outcomes['mysql:async_trailing_backslash'] = 'failed'
        detail = str(exc).splitlines()
        print('mysql:async_trailing_backslash FAIL', type(exc).__name__,
              detail[0][:180] if detail else '<no message>')
        traceback.print_exc(limit=4)
    try:
        await sqlserver_async_bracket_binding()
        outcomes['sqlserver:async_bracket_binding'] = 'passed'
        print('sqlserver:async_bracket_binding PASS')
    except Exception as exc:
        outcomes['sqlserver:async_bracket_binding'] = 'failed'
        detail = str(exc).splitlines()
        print('sqlserver:async_bracket_binding FAIL', type(exc).__name__,
              detail[0][:180] if detail else '<no message>')
        traceback.print_exc(limit=4)
    print('ISSUE34 GAP CHECKS:',
          {status: list(outcomes.values()).count(status)
           for status in ('passed', 'failed', 'skipped')})
    if 'failed' in outcomes.values():
        raise SystemExit(1)


if __name__ == '__main__':
    asyncio.run(main())
