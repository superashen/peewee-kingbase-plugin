"""Retest Oracle procedure result sets after DBMS_SQL access is available.

Run with the protected KINGBASE_* environment and the standalone plugin on
PYTHONPATH.  The report records observable results, never connection secrets.
"""

import asyncio
import json
from pathlib import Path

from peewee_kingbase import create_database

from run_plugin_pending_live import async_capabilities, procedure_result_sets
from smoke_clean_peewee import settings


def main():
    database, options = settings('oracle')
    db = create_database(database, mode='oracle', **options)
    try:
        db.connect()
        mode = str(db.execute_sql('SHOW database_mode').fetchone()[0]).lower()
        schema_usage = bool(db.execute_sql(
            "SELECT has_schema_privilege(current_user, 'dbms_sql', 'USAGE')"
        ).fetchone()[0])
        if mode != 'oracle' or not schema_usage:
            raise RuntimeError('Oracle mode and DBMS_SQL schema access are required')
        sync_result = procedure_result_sets(db, 'oracle')
    finally:
        if not db.is_closed():
            db.close()

    async_result = asyncio.run(async_capabilities('oracle'))[
        'procedure_result_sets']
    report = {
        'mode': mode,
        'dbms_sql_schema_usage': schema_usage,
        'scenario': 'one procedure emits SELECT 1 and SELECT 2 via DBMS_SQL.RETURN_RESULT',
        'sync': sync_result,
        'async': async_result,
        'group_navigation_supported': False,
    }
    path = (Path(__file__).resolve().parent / 'results' /
            'oracle_multi_result_retest_2026-12-13.json')
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print('Oracle DBMS_SQL access:', schema_usage)
    print('sync:', json.dumps(sync_result, ensure_ascii=False))
    print('async:', json.dumps(async_result, ensure_ascii=False))
    print('result:', path)
    if 'call_error' in async_result or async_result.get('visible_rows') != [[1], [2]]:
        raise AssertionError('Oracle asynchronous procedure did not return both rows')


if __name__ == '__main__':
    main()
