"""Live checks for pre-review items 1, 2, 6, 10, 15 and 16.

Uses randomized tables and the local test configuration. No credentials are
written to the result file.
"""

import asyncio
import json
import os
from pathlib import Path

import peewee
from peewee import AutoField, TextField

from peewee_kingbase import create_database
from peewee_kingbase.db_url import aconnect
from run_pre_review_live import (configured, error, oracle_nullable_join,
                                 table)
from smoke_clean_peewee import url_for


RESULT = Path(__file__).resolve().parent / 'results' / 'pre_review_config_exec_live.json'


async def fetchval(db, sql):
    cursor = await db.aexecute_sql(sql)
    return cursor.fetchone()[0]


async def async_options_and_isolation(mode):
    database, options = configured(mode)
    db = create_database(database, mode=mode, async_=True,
                         command_timeout=15, statement_cache_size=0,
                         isolation_level='SERIALIZABLE', **options)
    try:
        observed_mode = await fetchval(db, 'SHOW database_mode')
        isolation = await fetchval(db, 'SHOW default_transaction_isolation')

        async def expanded_pool_connection():
            try:
                return await fetchval(db, 'SHOW default_transaction_isolation')
            finally:
                await db.aclose()

        isolation_on_expansion = await asyncio.create_task(
            expanded_pool_connection())
        await db.aclose()
        isolation_after_reuse = await fetchval(db, 'SHOW default_transaction_isolation')
        try:
            await db.aexecute_sql('SELECT %s, %s', (1,))
        except ValueError as exc:
            bad_bind = error(exc)
        else:
            bad_bind = 'accepted'
        return {'mode': observed_mode, 'isolation': isolation,
                'isolation_on_expansion': isolation_on_expansion,
                'isolation_after_reuse': isolation_after_reuse,
                'mismatched_bind': bad_bind}
    finally:
        await db.close_pool()


async def async_url_options(mode):
    database, options = configured(mode)
    kwargs = {'ssl': False, 'command_timeout': 15,
              'statement_cache_size': 0}
    db = await aconnect(url_for(database, options), **kwargs)
    try:
        return {'mode': await fetchval(db, 'SHOW database_mode')}
    finally:
        await db.close_pool()


def merge_iterator_and_returning(mode):
    database, options = configured(mode)
    db = create_database(database, mode=mode, **options)
    name = table('merge_options')

    class Product(db.Model):
        id = AutoField()
        code = TextField(unique=True)
        title = TextField(column_name='display_name')

        class Meta:
            table_name = name

    result = {}
    try:
        db.connect()
        db.create_tables([Product])
        Product.create(code='A', title='old')
        Product.replace_many(iter([
            {'code': 'A', 'title': 'new'},
            {'code': 'B', 'title': 'second'},
        ])).on_conflict('REPLACE', conflict_target=[Product.code]).execute()
        result['rows'] = [(item.code, item.title) for item in
                          Product.select().order_by(Product.code)]

        write = Product.replace(code='A', title='third').on_conflict(
            'REPLACE', conflict_target=[Product.code])
        sql, params = write.sql()
        result['bare_merge'] = 'MERGE INTO' in sql
        for suffix in (' RETURNING id', ' OUTPUT inserted.id'):
            key = suffix.strip().split()[0].lower()
            try:
                cursor = db.execute_sql(sql + suffix, params)
                result[key] = {'rows': cursor.fetchall() if cursor.description
                               else [], 'description': bool(cursor.description)}
            except Exception as exc:
                result[key] = error(exc)
        for field in (Product.id, Product.title):
            try:
                query = write.returning(field)
                compiled, _ = query.sql()
                rows = list(query.execute())
                result['explicit_' + field.name] = {
                    'output_clause': ' OUTPUT ' in compiled,
                    'values': [getattr(row, field.name) if hasattr(row, field.name)
                               else row[0] for row in rows]}
            except Exception as exc:
                result['explicit_' + field.name] = error(exc)
        if mode == 'sqlserver':
            rows = list(write.returning(Product.id, Product.title).execute())
            result['explicit_two_fields'] = [(row.id, row.title) for row in rows]
            inserted = list(Product.replace(code='C', title='inserted').on_conflict(
                'REPLACE', conflict_target=[Product.code]).returning(Product.id).execute())
            result['inserted_output_id'] = inserted[0].id
            result['inserted_row_id'] = Product.get(Product.code == 'C').id
        return result
    finally:
        try:
            db.drop_tables([Product], safe=True)
        finally:
            if not db.is_closed():
                db.close()


async def main():
    source = Path(os.environ['PEEWEE_CLEAN_SOURCE']).resolve() / 'peewee.py'
    assert Path(peewee.__file__).resolve() == source
    output = {'peewee_version': peewee.__version__, 'results': {}}
    for mode in ('mysql', 'oracle', 'sqlserver'):
        for key, func in (('async_options_isolation', async_options_and_isolation),
                          ('async_url_options', async_url_options)):
            try:
                output['results'][mode + '.' + key] = await func(mode)
            except Exception as exc:
                output['results'][mode + '.' + key] = error(exc)
    for mode in ('oracle', 'sqlserver'):
        try:
            output['results'][mode + '.merge'] = merge_iterator_and_returning(mode)
        except Exception as exc:
            output['results'][mode + '.merge'] = error(exc)
    try:
        output['results']['oracle.nullable_join'] = await oracle_nullable_join()
    except Exception as exc:
        output['results']['oracle.nullable_join'] = error(exc)
    results = output['results']
    checks = {}
    for mode in ('mysql', 'oracle', 'sqlserver'):
        entry = results[mode + '.async_options_isolation']
        checks[mode + '.async_options_isolation'] = (
            entry.get('mode') == mode and
            str(entry.get('isolation')).lower() == 'serializable' and
            str(entry.get('isolation_on_expansion')).lower() == 'serializable' and
            str(entry.get('isolation_after_reuse')).lower() == 'serializable' and
            entry.get('mismatched_bind', {}).get('exception') == 'ValueError')
        checks[mode + '.async_url_options'] = (
            results[mode + '.async_url_options'].get('mode') == mode)
    for mode in ('oracle', 'sqlserver'):
        entry = results[mode + '.merge']
        checks[mode + '.merge_iterator'] = entry.get('rows') == [
            ('A', 'new'), ('B', 'second')]
    oracle = results['oracle.merge']
    checks['oracle.merge_returning_rejected'] = (
        oracle.get('returning', {}).get('exception') == 'ProgrammingError' and
        oracle.get('explicit_id', {}).get('exception') == 'ValueError' and
        oracle.get('explicit_title', {}).get('exception') == 'ValueError')
    sqlserver = results['sqlserver.merge']
    checks['sqlserver.merge_output'] = (
        sqlserver.get('output', {}).get('rows') == [(1,)] and
        sqlserver.get('explicit_id', {}).get('values') == [1] and
        sqlserver.get('explicit_title', {}).get('values') == ['third'] and
        sqlserver.get('explicit_two_fields') == [(1, 'third')] and
        sqlserver.get('inserted_output_id') == sqlserver.get('inserted_row_id'))
    join = results['oracle.nullable_join']
    checks['oracle.nullable_join'] = (
        join.get('normal') == join.get('streamed') == join.get('expected'))
    output['checks'] = checks
    RESULT.parent.mkdir(exist_ok=True)
    RESULT.write_text(json.dumps(output, ensure_ascii=False, indent=2, default=str) + '\n')
    print(json.dumps(output, ensure_ascii=False, indent=2, default=str))
    if not all(checks.values()):
        raise AssertionError('Live pre-review checks failed')


if __name__ == '__main__':
    asyncio.run(main())
