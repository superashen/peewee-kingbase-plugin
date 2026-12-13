"""Check combined OUT/INOUT parameters and two result groups via plugin APIs.

Uses disposable procedures and writes an evidence file without credentials.
"""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

from peewee_kingbase import create_database
from run_plugin_pending_live import safe_error
from smoke_clean_peewee import settings


RESULT = Path(__file__).resolve().parent / 'results' / 'procedure_out_multi_results_2026-12-13.json'


def procedure_sql(mode, name):
    if mode == 'mysql':
        return (f'CREATE PROCEDURE {name}(IN p_add INT, INOUT p_total INT, '
                'OUT p_text VARCHAR(30)) BEGIN '
                'SELECT p_add AS first_value; SELECT 22 AS second_value; '
                "SET p_total = p_total + p_add; SET p_text = 'done'; END")
    if mode == 'oracle':
        return (f'CREATE PROCEDURE {name}(p_add IN INTEGER, '
                'p_total IN OUT INTEGER, p_text OUT VARCHAR2) AS '
                'c SYS_REFCURSOR; BEGIN '
                'OPEN c FOR SELECT p_add AS first_value FROM dual; '
                'DBMS_SQL.RETURN_RESULT(c); '
                'OPEN c FOR SELECT 22 AS second_value FROM dual; '
                'DBMS_SQL.RETURN_RESULT(c); '
                "p_total := p_total + p_add; p_text := 'done'; END;")
    return (f'CREATE PROCEDURE {name} @p_add INT, @p_total INT OUTPUT, '
            '@p_text VARCHAR(30) OUTPUT AS BEGIN '
            'SELECT @p_add AS first_value; SELECT 22 AS second_value; '
            "SET @p_total = @p_total + @p_add; SET @p_text = 'done'; END")


def read_cursor(cursor):
    try:
        rows = [list(row) for row in cursor.fetchall()]
    except Exception as exc:
        return {'fetch_error': safe_error(exc)}
    result = {'visible_rows': rows, 'column_names': [c[0] for c in cursor.description]
              if cursor.description else []}
    try:
        result['nextset'] = cursor.nextset()
    except Exception as exc:
        result['nextset_error'] = safe_error(exc)
    return result


async def async_call(mode, database, options, name):
    db = create_database(database, mode=mode, async_=True, **options)
    try:
        try:
            outcome = await db.run(lambda: read_cursor(db.execute_sql(
                f'CALL {name}(%s, %s, %s)', (2, 5, None))))
        except Exception as exc:
            outcome = {'call_error': safe_error(exc)}
        try:
            outcome['subsequent_select'] = await db.run(
                lambda: int(db.execute_sql('SELECT 987').fetchone()[0]))
        except Exception as exc:
            outcome['subsequent_error'] = safe_error(exc)
        return outcome
    finally:
        await db.close_pool()


def run_mode(mode):
    database, options = settings(mode)
    fixture = create_database(database, mode=mode, **options)
    name = 'kbp_combined_' + uuid4().hex[:10]
    result = {'mode': mode, 'scenario': 'IN=2, INOUT=5, OUT=NULL; '
              'two SELECT result groups (2 and 22); expected OUT=7, done'}
    created = False
    try:
        try:
            fixture.execute_sql(procedure_sql(mode, name))
            created = True
            result['create'] = 'pass'
        except Exception as exc:
            result['create_error'] = safe_error(exc)
            return result
        try:
            result['sync'] = read_cursor(fixture.execute_sql(
                f'CALL {name}(%s, %s, %s)', (2, 5, None)))
        except Exception as exc:
            result['sync'] = {'call_error': safe_error(exc)}
        try:
            result['sync']['subsequent_select'] = int(fixture.execute_sql(
                'SELECT 987').fetchone()[0])
        except Exception as exc:
            result['sync']['subsequent_error'] = safe_error(exc)
        result['async'] = asyncio.run(async_call(mode, database, options, name))
        return result
    finally:
        if created:
            try:
                fixture.execute_sql(f'DROP PROCEDURE {name}')
                result['cleanup'] = 'pass'
            except Exception as exc:
                result['cleanup_error'] = safe_error(exc)
        if not fixture.is_closed():
            fixture.close()


def main():
    modes = {}
    for mode in ('mysql', 'oracle', 'sqlserver'):
        try:
            modes[mode] = run_mode(mode)
        except Exception as exc:
            modes[mode] = {'setup_error': safe_error(exc)}
    RESULT.parent.mkdir(exist_ok=True)
    RESULT.write_text(json.dumps({'modes': modes}, ensure_ascii=False, indent=2)
                      + '\n')
    for mode, value in modes.items():
        print(mode, 'created=', value.get('create'),
              'sync=', value.get('sync'), 'async=', value.get('async'))
    print('result:', RESULT)


if __name__ == '__main__':
    main()
