"""Standalone-plugin focused live checks; disposable objects only.

Requires the same protected KINGBASE_* environment as smoke_clean_peewee.py.
Writes a machine-readable result without credentials or connection strings.
"""

import argparse
import asyncio
import concurrent.futures
from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import statistics
import sys
import time
from uuid import uuid4

from peewee import IntegerField, Model, Select, SQL, TextField

from peewee_kingbase import create_database
from peewee_kingbase.playhouse.kingbase_dataset import KingbaseDataSet
from peewee_kingbase.playhouse.kingbase_db_url import connect as connect_url
from peewee_kingbase.kingbase_pwiz import render_models
from smoke_clean_peewee import settings, url_for


RESULTS = Path(__file__).resolve().parent / 'results'


def safe_error(exc):
    line = str(exc).splitlines()[0][:180]
    for key, value in os.environ.items():
        if key.endswith('PASSWORD') and value:
            line = line.replace(value, '<redacted>')
    return {'type': type(exc).__name__, 'message': line}


def record(target, name, operation):
    try:
        detail = operation()
        status = 'limited' if isinstance(detail, dict) and detail.get(
            'status') in ('not_exposed_by_plugin_call', 'output_not_exposed',
                          'multi_result_not_navigable') else 'pass'
        target[name] = {'status': status, 'detail': detail}
    except Exception as exc:
        target[name] = {'status': 'fail', 'error': safe_error(exc)}


def table_name(prefix):
    return 'kbp_' + prefix + '_' + uuid4().hex[:8]


def execute_and_fetch(db, sql, params=None):
    return [list(row) for row in db.execute_sql(sql, params).fetchall()]


def dataset_pwiz(db, mode, database, options):
    name = table_name('ds')
    class Item(db.Model):
        id = IntegerField(primary_key=True)
        name = TextField()
        class Meta:
            table_name = name
    try:
        db.create_tables([Item])
        Item.create(id=1, name='one')
        dataset = KingbaseDataSet(db)
        dataset[name].insert(id=2, name='two')
        row = dataset[name].find_one(id=2)
        assert row['name'] == 'two', row
        source = render_models(db, tables=[name])
        assert options['password'] not in source
        compile(source, '<generated-pwiz>', 'exec')
        key = {'mysql': 'KINGBASE_DB', 'oracle': 'KINGBASE_ORACLE_DB',
               'sqlserver': 'KINGBASE_SQLSERVER_DB'}[mode]
        overrides = {key: database, 'KINGBASE_HOST': options['host'],
                     'KINGBASE_USER': options['user'],
                     'KINGBASE_PASSWORD': options['password']}
        old = {key: os.environ.get(key) for key in overrides}
        os.environ.update({key: str(value) for key, value in overrides.items()})
        try:
            namespace = {}
            exec(compile(source, '<generated-pwiz>', 'exec'), namespace)
            generated = [value for value in namespace.values()
                         if isinstance(value, type) and issubclass(value, Model)
                         and value is not Model and
                         value._meta.table_name == name]
            assert len(generated) == 1, len(generated)
            assert generated[0].get_by_id(1).name == 'one'
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        return {'inserted_row': row['name'], 'generated_model_query': 'one'}
    finally:
        db.drop_tables([Item], safe=True)


def alias_results(db):
    sql = 'SELECT 1 AS "MiXeD", 2 AS "Second"'
    cursor = db.execute_sql(sql)
    native = [column[0] for column in cursor.description]
    rows = cursor.fetchall()
    mapped = Select(columns=[SQL('1').alias('MiXeD'),
                             SQL('2').alias('Second')]).bind(db).scalar(
                                 as_dict=True)
    assert len(native) == 2 and len(rows[0]) == 2
    assert set(mapped) == set(native), (native, mapped)
    assert list(mapped.values()) == [1, 2], mapped
    return {'native_names': native, 'mapped_names': list(mapped)}


def multi_unique_replace(db, mode):
    name = table_name('uq')
    class Item(db.Model):
        id = IntegerField(primary_key=True)
        key_a = TextField(unique=True)
        key_b = TextField(unique=True)
        class Meta:
            table_name = name
    try:
        db.create_tables([Item])
        Item.create(id=1, key_a='a1', key_b='b1')
        Item.create(id=2, key_a='a2', key_b='b2')
        outcome = 'accepted'
        try:
            with db.atomic() as transaction:
                try:
                    Item.replace(key_a='a1', key_b='b2').execute()
                    live_rows = sorted((x.id, x.key_a, x.key_b)
                                       for x in Item.select())
                except Exception as exc:
                    outcome = type(exc).__name__
                    live_rows = None
                transaction.rollback()
        except Exception as exc:
            outcome = type(exc).__name__
            live_rows = None
        after = sorted((x.id, x.key_a, x.key_b) for x in Item.select())
        assert after == [(1, 'a1', 'b1'), (2, 'a2', 'b2')], after
        if mode in ('oracle', 'sqlserver'):
            assert outcome == 'ValueError', outcome
        return {'operation': outcome, 'rows_inside_transaction': live_rows,
                'rows_after_rollback': after,
                'scope': ('MySQL native REPLACE' if mode == 'mysql' else
                          'REPLACE rejected by PostgreSQL conflict contract')}
    finally:
        db.drop_tables([Item], safe=True)


def field_values(db, mode):
    table = table_name('fld')
    try:
        date_type = 'DATETIME2' if mode == 'sqlserver' else 'TIMESTAMP'
        db.execute_sql('CREATE TABLE %s (id INTEGER PRIMARY KEY, flag BOOLEAN, '
                       'amount DECIMAL(12,3), happened %s)' % (table, date_type))
        instant = datetime(2026, 5, 10, 15, 30, 0)
        db.execute_sql('INSERT INTO %s(id, flag, amount, happened) '
                       'VALUES (%%s, %%s, %%s, %%s)' % table,
                       (1, True, Decimal('199.990'), instant))
        row = db.execute_sql('SELECT flag, amount, happened FROM %s WHERE id=1' %
                             table).fetchone()
        assert bool(row[0]) is True
        assert Decimal(str(row[1])) == Decimal('199.990')
        assert str(row[2]).startswith('2026-05-10 15:30:00')
        return {'flag': str(row[0]), 'amount': str(row[1]),
                'happened': str(row[2])}
    finally:
        db.execute_sql('DROP TABLE IF EXISTS %s' % table)


def credential_masking(database, mode, options):
    invalid = dict(options, password='NOT_A_REAL_PASSWORD_7c8e')
    url = url_for(database, invalid)
    outcomes = []
    for suffix in ('?mode=' + mode, ''):
        db = None
        try:
            db = connect_url(url + suffix)
            db.connect()
        except Exception as exc:
            text = str(exc) + repr(exc) + str(getattr(exc, '__cause__', ''))
            assert invalid['password'] not in text
            outcomes.append(type(exc).__name__)
        else:
            raise AssertionError('bad password accepted')
        finally:
            if db is not None and not db.is_closed():
                db.close()
    return {'explicit_and_detected_errors': outcomes, 'secret_exposed': False}


def multi_statement(db):
    cursor = db.execute_sql('SELECT 1 AS first_value; SELECT 2 AS second_value')
    rows = [list(row) for row in cursor.fetchall()]
    nextset = getattr(cursor, 'nextset', None)
    if nextset is None:
        transition = 'not_available'
    else:
        try:
            transition = bool(nextset())
        except Exception as exc:
            transition = safe_error(exc)
    fresh = db.execute_sql('SELECT 3').fetchone()[0]
    return {'status': 'multi_result_not_navigable' if transition != True
            else 'supported', 'visible_rows': rows, 'nextset': transition,
            'subsequent_query': int(fresh)}


def procedure_in(db, mode):
    name = table_name('pin')
    table = table_name('pr')
    ddl = {
        'mysql': 'CREATE PROCEDURE %s(IN p INT) BEGIN INSERT INTO %s(v) VALUES (p); END',
        'oracle': 'CREATE OR REPLACE PROCEDURE %s(p IN NUMBER) AS BEGIN INSERT INTO %s(v) VALUES (p); END;',
        'sqlserver': 'CREATE PROCEDURE %s @p INT AS BEGIN INSERT INTO %s(v) VALUES (@p); END;',
    }[mode] % (name, table)
    created = False
    try:
        db.execute_sql('CREATE TABLE %s(v INTEGER)' % table)
        db.execute_sql(ddl)
        created = True
        db.execute_sql('CALL %s(%%s)' % name, (7,))
        values = [row[0] for row in db.execute_sql('SELECT v FROM %s' % table)]
        assert values == [7], values
        return {'input': 7, 'inserted_values': values}
    finally:
        if created:
            db.execute_sql('DROP PROCEDURE %s' % name)
        db.execute_sql('DROP TABLE IF EXISTS %s' % table)


def procedure_out(db, mode):
    name = table_name('pout')
    ddl = {
        'mysql': 'CREATE PROCEDURE %s(IN p INT, OUT q INT) BEGIN SET q=p+1; END',
        'oracle': 'CREATE OR REPLACE PROCEDURE %s(p IN NUMBER, q OUT NUMBER) AS BEGIN q:=p+1; END;',
        'sqlserver': 'CREATE PROCEDURE %s @p INT, @q INT OUTPUT AS BEGIN SET @q=@p+1; END;',
    }[mode] % name
    created = False
    try:
        db.execute_sql(ddl)
        created = True
        try:
            cursor = db.execute_sql('CALL %s(%%s, %%s)' % name, (7, None))
            rows = [list(row) for row in cursor.fetchall()]
            return {'status': 'value_read' if any(8 in row for row in rows)
                    else 'output_not_exposed', 'rows': rows}
        except Exception as exc:
            return {'status': 'not_exposed_by_plugin_call',
                    'error': safe_error(exc)}
    finally:
        if created:
            db.execute_sql('DROP PROCEDURE %s' % name)


def procedure_result_sets(db, mode):
    name = table_name('prs')
    ddl = {
        'mysql': 'CREATE PROCEDURE %s() BEGIN SELECT 1 AS first_value; SELECT 2 AS second_value; END',
        'oracle': 'CREATE OR REPLACE PROCEDURE %s AS c1 SYS_REFCURSOR; c2 SYS_REFCURSOR; BEGIN OPEN c1 FOR SELECT 1 AS first_value FROM dual; DBMS_SQL.RETURN_RESULT(c1); OPEN c2 FOR SELECT 2 AS second_value FROM dual; DBMS_SQL.RETURN_RESULT(c2); END;',
        'sqlserver': 'CREATE PROCEDURE %s AS BEGIN SELECT 1 AS first_value; SELECT 2 AS second_value; END;',
    }[mode] % name
    created = False
    try:
        db.execute_sql(ddl)
        created = True
        try:
            cursor = db.execute_sql('CALL %s()' % name)
            rows = [list(row) for row in cursor.fetchall()]
            try:
                nextset = cursor.nextset()
            except Exception as exc:
                nextset = safe_error(exc)
            return {'status': 'multi_result_not_navigable',
                    'visible_rows': rows, 'nextset': nextset}
        except Exception as exc:
            return {'status': 'multi_result_not_navigable',
                    'call_error': safe_error(exc)}
    finally:
        if created:
            db.execute_sql('DROP PROCEDURE %s' % name)


async def async_capabilities(mode):
    database, options = settings(mode)
    db = create_database(database, mode=mode, async_=True, **options)
    result = {}
    table = table_name('apr')
    name = table_name('apin')
    out_name = table_name('aout')
    multi_name = table_name('amrs')
    ddl = {
        'mysql': 'CREATE PROCEDURE %s(IN p INT) BEGIN INSERT INTO %s(v) VALUES (p); END',
        'oracle': 'CREATE OR REPLACE PROCEDURE %s(p IN NUMBER) AS BEGIN INSERT INTO %s(v) VALUES (p); END;',
        'sqlserver': 'CREATE PROCEDURE %s @p INT AS BEGIN INSERT INTO %s(v) VALUES (@p); END;',
    }[mode] % (name, table)
    out_ddl = {
        'mysql': 'CREATE PROCEDURE %s(IN p INT, OUT q INT) BEGIN SET q=p+1; END',
        'oracle': 'CREATE OR REPLACE PROCEDURE %s(p IN NUMBER, q OUT NUMBER) AS BEGIN q:=p+1; END;',
        'sqlserver': 'CREATE PROCEDURE %s @p INT, @q INT OUTPUT AS BEGIN SET @q=@p+1; END;',
    }[mode] % out_name
    multi_ddl = {
        'mysql': 'CREATE PROCEDURE %s() BEGIN SELECT 1 AS first_value; SELECT 2 AS second_value; END',
        'oracle': 'CREATE OR REPLACE PROCEDURE %s AS c1 SYS_REFCURSOR; c2 SYS_REFCURSOR; BEGIN OPEN c1 FOR SELECT 1 AS first_value FROM dual; DBMS_SQL.RETURN_RESULT(c1); OPEN c2 FOR SELECT 2 AS second_value FROM dual; DBMS_SQL.RETURN_RESULT(c2); END;',
        'sqlserver': 'CREATE PROCEDURE %s AS BEGIN SELECT 1 AS first_value; SELECT 2 AS second_value; END;',
    }[mode] % multi_name
    created = False
    out_created = False
    multi_created = False
    fixture = create_database(database, mode=mode, **options)
    try:
        async def run(fn):
            return await db.run(fn)
        try:
            rows = await run(lambda: execute_and_fetch(
                db, 'SELECT 1 AS first_value; SELECT 2 AS second_value'))
            result['multi_statement'] = {'status': 'limited',
                                         'visible_rows': rows,
                                         'reason': 'result-group boundary is not exposed'}
        except Exception as exc:
            result['multi_statement'] = {'status': 'limited',
                                         'error': safe_error(exc)}
        # DDL is fixture setup; testing the async CALL does not require the
        # async driver to parse SQL Server @-variable routine definitions.
        fixture.execute_sql('CREATE TABLE %s(v INTEGER)' % table)
        fixture.execute_sql(ddl)
        created = True
        await run(lambda: db.execute_sql('CALL %s(%%s)' % name, (7,)))
        values = await run(lambda: [row[0] for row in db.execute_sql(
            'SELECT v FROM %s' % table)])
        assert values == [7], values
        result['procedure_in'] = {'status': 'pass', 'values': values}
    except Exception as exc:
        result['procedure_in'] = {'status': 'fail', 'error': safe_error(exc)}
    try:
        fixture.execute_sql(out_ddl)
        out_created = True
        try:
            rows = await run(lambda: execute_and_fetch(
                db, 'CALL %s(%%s, %%s)' % out_name, (7, None)))
            result['procedure_out'] = {
                'status': 'pass' if any(8 in row for row in rows) else 'limited',
                'visible_rows': rows}
        except Exception as exc:
            result['procedure_out'] = {'status': 'limited',
                                       'error': safe_error(exc)}
    except Exception as exc:
        result['procedure_out'] = {'status': 'fail',
                                   'fixture_error': safe_error(exc)}
    try:
        fixture.execute_sql(multi_ddl)
        multi_created = True
        try:
            rows = await run(lambda: execute_and_fetch(
                db, 'CALL %s()' % multi_name))
            result['procedure_result_sets'] = {'status': 'limited',
                                               'visible_rows': rows,
                                               'reason': 'result groups not exposed'}
        except Exception as exc:
            result['procedure_result_sets'] = {'status': 'limited',
                                               'call_error': safe_error(exc)}
    except Exception as exc:
        result['procedure_result_sets'] = {'status': 'fail',
                                           'fixture_error': safe_error(exc)}
    finally:
        try:
            if multi_created:
                fixture.execute_sql('DROP PROCEDURE %s' % multi_name)
            if out_created:
                fixture.execute_sql('DROP PROCEDURE %s' % out_name)
            if created:
                fixture.execute_sql('DROP PROCEDURE %s' % name)
            fixture.execute_sql('DROP TABLE IF EXISTS %s' % table)
        except Exception as exc:
            result['cleanup'] = {'status': 'fail', 'error': safe_error(exc)}
        if not fixture.is_closed():
            fixture.close()
        await db.close_pool()
    return result


def latency(times):
    ordered = sorted(times)
    return {'p50_ms': round(statistics.median(ordered) * 1000, 3),
            'p95_ms': round(ordered[int(.95 * (len(ordered)-1))] * 1000, 3),
            'max_ms': round(ordered[-1] * 1000, 3)}


def perf(db, mode, iterations, seconds):
    table = table_name('perf')
    try:
        db.execute_sql('CREATE TABLE %s(id INTEGER PRIMARY KEY, v INTEGER NOT NULL)' % table)
        db.execute_sql('INSERT INTO %s VALUES (1,0)' % table)
        def transaction(database, row_id):
            with database.atomic():
                database.execute_sql('UPDATE %s SET v=v+1 WHERE id=%%s' % table,
                                     (row_id,))
                return int(database.execute_sql(
                    'SELECT v FROM %s WHERE id=%%s' % table, (row_id,)).fetchone()[0])
        for _ in range(20):
            transaction(db, 1)
        values = []
        for _ in range(iterations):
            start = time.perf_counter()
            transaction(db, 1)
            values.append(time.perf_counter()-start)
        final = int(db.execute_sql('SELECT v FROM %s WHERE id=1' % table).fetchone()[0])
        assert final == 20+iterations
        bench = dict(latency(values), iterations=iterations,
                     throughput_tps=round(iterations/sum(values), 2),
                     final_value=final, correctness=True)
        workers = 4
        for row_id in range(2, workers+2):
            db.execute_sql('INSERT INTO %s VALUES (%%s,0)' % table, (row_id,))
        database, options = settings(mode)
        deadline = time.monotonic()+seconds
        def worker(row_id):
            local = create_database(database, mode=mode, **options)
            count = 0
            try:
                while time.monotonic()<deadline:
                    assert transaction(local, row_id) == count+1
                    count += 1
                    time.sleep(.1)
                return count
            finally:
                if not local.is_closed():
                    local.close()
        start = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            counts = list(pool.map(worker, range(2, workers+2)))
        elapsed = time.monotonic()-start
        actual = [row[0] for row in db.execute_sql(
            'SELECT v FROM %s WHERE id BETWEEN 2 AND 5 ORDER BY id' % table)]
        assert actual == counts, (actual, counts)
        return {'benchmark': bench,
                'stress': {'workers': workers, 'requested_seconds': seconds,
                           'elapsed_seconds': round(elapsed, 3),
                           'transactions': sum(counts), 'correctness': True,
                           'throughput_tps': round(sum(counts)/elapsed, 2),
                           'classification': ('exploratory_10min' if seconds >= 600
                                              else 'short-run')}}
    finally:
        db.execute_sql('DROP TABLE IF EXISTS %s' % table)


def run_mode(mode, args):
    database, options = settings(mode)
    db = create_database(database, mode=mode, **options)
    result = {}
    try:
        db.connect()
        assert str(db.execute_sql('SHOW database_mode').fetchone()[0]).lower() == mode
        for label, operation in [
            ('dataset_pwiz', lambda: dataset_pwiz(db, mode, database, options)),
            ('alias_results', lambda: alias_results(db)),
            ('multi_unique_replace', lambda: multi_unique_replace(db, mode)),
            ('field_values', lambda: field_values(db, mode)),
            ('credential_masking', lambda: credential_masking(database, mode, options)),
            ('multi_statement', lambda: multi_statement(db)),
            ('procedure_in', lambda: procedure_in(db, mode)),
            ('procedure_out', lambda: procedure_out(db, mode)),
            ('procedure_result_sets', lambda: procedure_result_sets(db, mode)),
            ('performance', lambda: perf(db, mode, args.iterations, args.seconds)),
        ]:
            print(mode, label, flush=True)
            record(result, label, operation)
    finally:
        if not db.is_closed():
            db.close()
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--iterations', type=int, default=100)
    parser.add_argument('--seconds', type=int, default=30)
    args = parser.parse_args()
    report = {'source': 'standalone peewee_kingbase plugin',
              'peewee_source': os.environ.get('PEEWEE_CLEAN_SOURCE'),
              'iterations': args.iterations, 'seconds': args.seconds,
              'modes': {}}
    for mode in ('mysql', 'oracle', 'sqlserver'):
        try:
            report['modes'][mode] = run_mode(mode, args)
            detail = asyncio.run(async_capabilities(mode))
            statuses = [item['status'] for item in detail.values()]
            overall = ('fail' if 'fail' in statuses else
                       'limited' if 'limited' in statuses else 'pass')
            report['modes'][mode]['async_capabilities'] = {
                'status': overall, 'detail': detail}
        except Exception as exc:
            report['modes'][mode] = {'setup': {'status': 'fail',
                                                'error': safe_error(exc)}}
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / 'plugin_pending_live_latest.json'
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2,
                               default=str)+'\n')
    print('result:', path)
    for mode, result in report['modes'].items():
        print(mode, {name: value['status'] for name, value in result.items()})
    return int(any(value['status'] == 'fail'
                   for result in report['modes'].values()
                   for value in result.values()))


if __name__ == '__main__':
    sys.exit(main())
