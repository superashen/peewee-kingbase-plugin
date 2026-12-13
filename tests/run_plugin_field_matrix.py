"""Mode-specific value round trips through the public database factory."""

import json
from pathlib import Path
from uuid import uuid4

from peewee_kingbase import create_database
from smoke_clean_peewee import settings


RESULTS = Path(__file__).resolve().parent / 'results'


def check(db, kind, column_type, value_sql, expected):
    table = 'kbp_%s_%s' % (kind, uuid4().hex[:8])
    created = False
    try:
        db.execute_sql('CREATE TABLE %s(id INTEGER PRIMARY KEY, v %s)' %
                       (table, column_type))
        created = True
        db.execute_sql('INSERT INTO %s(id,v) VALUES (1,%s)' %
                       (table, value_sql))
        value = db.execute_sql('SELECT v FROM %s WHERE id=1' % table).fetchone()[0]
        assert expected(value), repr(value)
        return {'status': 'pass', 'value_type': type(value).__name__,
                'value': str(value)[:100]}
    except Exception as exc:
        return {'status': 'not_supported_or_failed',
                'error_type': type(exc).__name__,
                'error': str(exc).splitlines()[0][:130]}
    finally:
        if created:
            db.execute_sql('DROP TABLE IF EXISTS %s' % table)


def main():
    results = {}
    for mode in ('mysql', 'oracle', 'sqlserver'):
        database, options = settings(mode)
        db = create_database(database, mode=mode, **options)
        try:
            db.connect()
            results[mode] = {
                'jsonb': check(db, 'js', 'JSONB',
                               "CAST('{\"a\":1}' AS JSONB)",
                               lambda v: v == {'a': 1} or
                               isinstance(v, str) and json.loads(v) == {'a': 1}),
                'uuid': check(db, 'uid', 'UUID',
                              "CAST('123e4567-e89b-12d3-a456-426614174000' AS UUID)",
                              lambda v: str(v) == '123e4567-e89b-12d3-a456-426614174000'),
                'integer_array': check(db, 'arr', 'INTEGER[]',
                                       'ARRAY[1,2]',
                                       lambda v: list(v) == [1, 2]),
            }
        finally:
            if not db.is_closed():
                db.close()
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / 'plugin_field_matrix_2026-12-13.json'
    path.write_text(json.dumps(results, ensure_ascii=False, indent=2)+'\n')
    for mode, items in results.items():
        print(mode, {key: value['status'] for key, value in items.items()})
    print('result:', path)


if __name__ == '__main__':
    main()
