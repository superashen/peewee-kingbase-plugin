"""Live three-mode SQL, schema, and transaction/JSON combination checks.

Uses only disposable objects in the configured test databases. Result records
contain no credentials. Run from the plugin repository with clean Peewee 4.2.6
and the external Kingbase drivers available on PYTHONPATH.
"""

import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import ksycopg2
import peewee
from peewee import IntegerField, JSONField, TextField

from peewee_kingbase import create_database
from peewee_kingbase.playhouse.kingbase_async import translate_placeholders
from peewee_kingbase.playhouse.kingbase_reflection import introspect
from run_plugin_pending_live import safe_error
from smoke_clean_peewee import settings


MODES = ('mysql', 'oracle', 'sqlserver')
RESULT = Path(__file__).resolve().parent / 'results' / 'plugin_combination_matrix_latest.json'


def writable_settings(mode):
    _, options = settings(mode)
    return os.environ['KINGBASE_DB'], options


def query_cases(mode):
    cases = [
        ('literal_comment_bind',
         "SELECT 'x%s' AS lit, %s AS bound /* %%s ignored */",
         ('bound',), ('x%s', 'bound')),
        ('percent_literal_bind',
         "SELECT '100%%' AS lit, %s AS bound", ('bound',),
         ('100%%', 'bound')),
        ('two_bound_order',
         "SELECT %s AS first_value, 'x%s' AS lit, %s AS second_value "
         '/* %%s ignored */', ('first', 'second'),
         ('first', 'x%s', 'second')),
        ('json_operator_bind',
         "SELECT ('{\"n\":42}'::jsonb #>> '{n}') AS value, %s AS bound",
         ('bound',), ('42', 'bound')),
        ('json_lexical_bound_order',
         "SELECT %s AS first_value, ('{\"n\":42}'::jsonb #>> '{n}') "
         "AS value, 'x%s' AS lit, %s AS second_value /* %%s ignored */",
         ('first', 'second'), ('first', '42', 'x%s', 'second')),
        ('dollar_quote_bind',
         'SELECT $$%s$$ AS lit, %s AS bound', ('bound',),
         ('%s', 'bound')),
    ]
    if mode == 'mysql':
        cases.append(('hash_comment_bind',
                      'SELECT %s AS bound # %%s ignored\n',
                      ('bound',), ('bound',)))
    elif mode == 'oracle':
        cases.append(('q_quote_bind',
                      "SELECT q'[%s]' AS lit, %s AS bound",
                      ('bound',), ('%s', 'bound')))
    else:
        cases.append(('bracket_identifier_bind',
                      'SELECT %s AS [bound%s]', ('bound',), ('bound',)))
    for name, sql, params, expected in cases:
        if mode == 'oracle':
            sql += ' FROM DUAL'
        yield name, sql, params, expected


def driver_has_same_error(database, options, sql, params):
    """Distinguish DB-API formatting limits from plugin-only behavior."""
    conn = ksycopg2.connect(dbname=database, **options)
    try:
        try:
            conn.cursor().execute(sql, params)
        except IndexError:
            return True
        return False
    finally:
        conn.close()


def sync_query(mode, name, sql, params, expected):
    database, options = settings(mode)
    db = create_database(database, mode=mode, **options)
    try:
        try:
            actual = tuple(db.execute_sql(sql, params).fetchone())
        except IndexError:
            if (name in ('dollar_quote_bind', 'bracket_identifier_bind') and
                    driver_has_same_error(database, options, sql, params)):
                return {'status': 'driver_limit',
                        'detail': 'Direct ksycopg2 has the same DB-API marker error'}
            raise
        assert actual == expected, (actual, expected)
        return {'status': 'pass', 'returned': actual}
    finally:
        if not db.is_closed():
            db.close()


async def async_query(mode, name, sql, params, expected):
    database, options = settings(mode)
    db = create_database(database, mode=mode, async_=True, **options)
    try:
        translated = translate_placeholders(sql, params, kes_mode=mode)
        assert all(translated.count('$%d' % n) == 1
                   for n in range(1, len(params) + 1)), translated
        actual = tuple((await db.aexecute_sql(sql, params)).fetchone())
        assert actual == expected, (actual, expected)
        return {'status': 'pass', 'returned': actual,
                'bound_markers': len(params)}
    finally:
        await db.close_pool()


def make_model(db, table, schema=None, special=False):
    meta = type('Meta', (), {'table_name': table, 'schema': schema})
    return type('Item', (db.Model,), {
        'id': IntegerField(primary_key=True),
        'code': TextField(unique=True),
        'note': TextField(column_name='say"hi' if special else 'note_plain'),
        'Meta': meta})


def quote_schema(mode, schema):
    marker = '`' if mode == 'mysql' else '"'
    return marker + schema + marker


def inspect_table(db, schema, table, special):
    assert table in db.get_tables(schema=schema)
    columns = db.get_columns(table, schema=schema)
    assert {col.name for col in columns} >= {
        'id', 'code', 'say"hi' if special else 'note_plain'}
    indexes = db.get_indexes(table, schema=schema)
    assert any(index.unique for index in indexes)
    metadata = introspect(db, schema=schema)
    assert table in metadata.model_names
    return {'columns': sorted(col.name for col in columns),
            'unique_indexes': sum(bool(index.unique) for index in indexes),
            'reflected': table in metadata.model_names}


def compiled_insert(Item, schema, table, mode):
    sql, params = Item.insert(id=2, code='B', note='compiled-value').sql()
    quoted_table = table if mode == 'mysql' else table.replace('"', '""')
    assert schema in sql and quoted_table in sql, sql
    assert len(params) == 3, (sql, params)
    assert set(params) == {2, 'B', 'compiled-value'}, (sql, params)
    return sql, params


def sync_schema(mode, special):
    database, options = writable_settings(mode)
    db = create_database(database, mode=mode, **options)
    schema = 'kbp_matrix_' + uuid4().hex[:8]
    table = ('entry"part_' if special else 'entry_plain_') + uuid4().hex[:6]
    Item = make_model(db, table, schema, special)
    schema_created = table_created = False
    try:
        db.connect()
        db.execute_sql('CREATE SCHEMA ' + quote_schema(mode, schema))
        schema_created = True
        db.create_tables([Item], safe=False)
        table_created = True
        Item.create(id=1, code='A', note='sync-value')
        assert Item.get_by_id(1).note == 'sync-value'
        sql, params = compiled_insert(Item, schema, table, mode)
        db.execute_sql(sql, params)
        second = Item.get_by_id(2)
        assert (second.code, second.note) == ('B', 'compiled-value')
        detail = inspect_table(db, schema, table, special)
        detail['returned'] = 'sync-value'
        detail['compiled_insert_sql'] = sql
        detail['compiled_params'] = params
        detail['written_rows'] = 2
        return {'status': 'pass', **detail}
    finally:
        try:
            if table_created:
                db.drop_tables([Item], safe=True)
            if schema_created:
                db.execute_sql('DROP SCHEMA ' + quote_schema(mode, schema))
        finally:
            if not db.is_closed():
                db.close()


async def async_schema(mode, special):
    database, options = writable_settings(mode)
    db = create_database(database, mode=mode, async_=True, **options)
    schema = 'kbp_matrix_' + uuid4().hex[:8]
    table = ('entry"part_' if special else 'entry_plain_') + uuid4().hex[:6]
    Item = make_model(db, table, schema, special)
    schema_created = table_created = False
    try:
        await db.aexecute_sql('CREATE SCHEMA ' + quote_schema(mode, schema))
        schema_created = True
        await db.acreate_tables([Item], safe=False)
        table_created = True
        await Item.acreate(id=1, code='A', note='async-value')
        assert (await Item.aget_by_id(1)).note == 'async-value'
        sql, params = compiled_insert(Item, schema, table, mode)
        translated = translate_placeholders(sql, params, kes_mode=mode)
        assert all(translated.count('$%d' % n) == 1
                   for n in range(1, len(params) + 1)), translated
        await db.aexecute_sql(sql, params)
        second = await Item.aget_by_id(2)
        assert (second.code, second.note) == ('B', 'compiled-value')
        detail = await db.run(lambda: inspect_table(db, schema, table, special))
        detail['returned'] = 'async-value'
        detail['compiled_insert_sql'] = sql
        detail['compiled_params'] = params
        detail['written_rows'] = 2
        return {'status': 'pass', **detail}
    finally:
        try:
            if table_created:
                await db.adrop_tables([Item], safe=True)
            if schema_created:
                await db.aexecute_sql('DROP SCHEMA ' + quote_schema(mode, schema))
        finally:
            await db.close_pool()


async def transaction_json(mode):
    database, options = writable_settings(mode)
    db = create_database(database, mode=mode, async_=True, **options)
    table = 'kbp_txjson_' + uuid4().hex[:8]
    calls = []

    def dumps(value):
        calls.append(value)
        return json.dumps({'wrapped': value}, ensure_ascii=False)

    class Item(db.Model):
        id = IntegerField(primary_key=True)
        data = JSONField(dumps=dumps)

        class Meta:
            table_name = table

    payload = {'name': '中文', 'n': 42}
    table_created = False
    try:
        default = (await db.aexecute_sql(
            'SHOW default_transaction_isolation')).fetchone()[0]
        await db.acreate_tables([Item], safe=False)
        table_created = True
        async with db.atomic(isolation='serializable'):
            within = (await db.aexecute_sql(
                'SHOW transaction_isolation')).fetchone()[0]
            await Item.acreate(id=1, data=payload)
            assert (await Item.aget_by_id(1)).data == {'wrapped': payload}
        after = (await db.aexecute_sql(
            'SHOW transaction_isolation')).fetchone()[0]
        assert within == 'serializable', within
        assert after == default, (after, default)
        assert calls == [payload], calls
        assert (await Item.aget_by_id(1)).data == {'wrapped': payload}
        return {'status': 'pass', 'within': within, 'after': after,
                'dumps_calls': len(calls), 'returned': {'wrapped': payload}}
    finally:
        try:
            if table_created:
                await db.adrop_tables([Item], safe=True)
        finally:
            await db.close_pool()


def sync_transaction_json(mode):
    database, options = writable_settings(mode)
    db = create_database(database, mode=mode, **options)
    table = 'kbp_txjson_' + uuid4().hex[:8]
    calls = []

    def dumps(value):
        calls.append(value)
        return json.dumps({'wrapped': value}, ensure_ascii=False)

    class Item(db.Model):
        id = IntegerField(primary_key=True)
        data = JSONField(dumps=dumps)

        class Meta:
            table_name = table

    payload = {'name': '中文', 'n': 42}
    table_created = False
    try:
        default = db.execute_sql('SHOW default_transaction_isolation').fetchone()[0]
        db.create_tables([Item], safe=False)
        table_created = True
        with db.atomic(isolation_level='SERIALIZABLE'):
            within = db.execute_sql('SHOW transaction_isolation').fetchone()[0]
            Item.create(id=1, data=payload)
            assert Item.get_by_id(1).data == {'wrapped': payload}
        after = db.execute_sql('SHOW transaction_isolation').fetchone()[0]
        with db.atomic():
            next_transaction = db.execute_sql(
                'SHOW transaction_isolation').fetchone()[0]
        assert within == 'serializable', within
        assert calls == [payload], calls
        assert Item.get_by_id(1).data == {'wrapped': payload}
        return {'status': 'pass' if next_transaction == default else 'fail',
                'within': within, 'after': after, 'default': default,
                'next_transaction': next_transaction,
                'dumps_calls': len(calls), 'returned': {'wrapped': payload}}
    finally:
        try:
            if table_created:
                db.drop_tables([Item], safe=True)
        finally:
            if not db.is_closed():
                db.close()


async def check(results, key, operation):
    try:
        value = operation()
        results[key] = await value if asyncio.iscoroutine(value) else value
    except Exception as exc:
        results[key] = {'status': 'fail', 'error': safe_error(exc)}
    print(key, results[key]['status'], flush=True)


async def main():
    clean_source = Path(os.environ['PEEWEE_CLEAN_SOURCE']).resolve()
    assert Path(peewee.__file__).resolve() == clean_source / 'peewee.py'
    assert peewee.__version__ == '4.2.6'
    results = {}
    for mode in MODES:
        for name, sql, params, expected in query_cases(mode):
            await check(results, mode + '.sync.sql.' + name,
                        lambda m=mode, n=name, s=sql, p=params, e=expected:
                        sync_query(m, n, s, p, e))
            await check(results, mode + '.async.sql.' + name,
                        lambda m=mode, n=name, s=sql, p=params, e=expected:
                        async_query(m, n, s, p, e))
        for special in (False, True):
            suffix = 'schema_special' if special else 'schema_plain'
            await check(results, mode + '.sync.' + suffix,
                        lambda m=mode, s=special: sync_schema(m, s))
            await check(results, mode + '.async.' + suffix,
                        lambda m=mode, s=special: async_schema(m, s))
        await check(results, mode + '.async.isolation_json',
                    lambda m=mode: transaction_json(m))
        await check(results, mode + '.sync.isolation_json',
                    lambda m=mode: sync_transaction_json(m))
    counts = {status: sum(x['status'] == status for x in results.values())
              for status in ('pass', 'fail', 'driver_limit')}
    RESULT.parent.mkdir(exist_ok=True)
    RESULT.write_text(json.dumps({'peewee_version': peewee.__version__,
                                  'counts': counts, 'results': results},
                                 ensure_ascii=False, indent=2) + '\n',
                      encoding='utf-8')
    print('summary', counts, 'result:', RESULT)
    return int(counts['fail'] > 0)


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
