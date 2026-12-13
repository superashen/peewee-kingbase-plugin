"""Check MySQL-mode configuration and value semantics in a disposable DB.

Requires the same clean Peewee source and PYTHONPATH as the official runner.
The script does not change a shared instance's persistent settings.
"""

import datetime
import json
import secrets
from pathlib import Path

from peewee import AutoField, DateTimeField, JSONField, TextField, Value
from peewee_kingbase import create_database

from run_official_plugin_suite import system_sql


def observe(fn_):
    try:
        return {'value': fn_()}
    except Exception as exc:
        return {'error': type(exc).__name__, 'message': str(exc)[:300]}


def main():
    suffix = secrets.token_hex(5)
    role, name = 'kbp_' + suffix, 'kbpdb_' + suffix
    password = secrets.token_urlsafe(24)
    created_role = created_db = False
    results = {}
    try:
        assert system_sql('mysql', 'SHOW database_mode').lower() == 'mysql'
        system_sql('mysql', "CREATE USER %s WITH LOGIN PASSWORD '%s'" %
                   (role, password))
        created_role = True
        system_sql('mysql', 'CREATE DATABASE `%s` OWNER %s' % (name, role))
        created_db = True
        db = create_database(name, mode='mysql', host='127.0.0.1',
                             port=54323, user=role, password=password)

        class DateTime6Field(DateTimeField):
            field_type = 'DATETIME(6)'

        class Dates(db.Model):
            id = AutoField()
            ordinary = DateTimeField(null=True)
            precise = DateTime6Field(null=True)

        class Records(db.Model):
            id = AutoField()
            name = TextField()
            data = JSONField(null=True)

        with db.connection_context():
            results['sql_mode_default'] = db.execute_sql(
                'SHOW sql_mode').fetchone()[0]
            db.create_tables([Dates, Records])

            db.execute_sql('CREATE TABLE required_values '
                           '(id INTEGER PRIMARY KEY, value INTEGER NOT NULL)')
            db.execute_sql('INSERT INTO required_values VALUES (1, NULL)')
            results['not_null'] = {
                'default_value': db.execute_sql(
                    'SELECT value FROM required_values WHERE id = 1'
                ).fetchone()[0]}
            combined = results['sql_mode_default'] + ',STRICT_ALL_TABLES'
            results['not_null']['combined_setting'] = observe(
                lambda: db.execute_sql('SET sql_mode = %s', (combined,)))
            db.rollback()
            results['not_null']['strict_setting'] = observe(
                lambda: (db.execute_sql(
                    'SET sql_mode = %s', ('STRICT_ALL_TABLES',)),
                    db.execute_sql('SHOW sql_mode').fetchone()[0])[1])
            if 'value' in results['not_null']['strict_setting']:
                results['not_null']['strict_insert'] = observe(
                    lambda: db.execute_sql(
                        'INSERT INTO required_values VALUES (2, NULL)'))
                db.rollback()

            stamp = datetime.datetime(2020, 1, 2, 3, 4, 5, 123456)
            row = Dates.create(ordinary=stamp, precise=stamp)
            read = Dates.get_by_id(row.id)
            results['date_precision'] = {
                'input': stamp.isoformat(),
                'ordinary': str(read.ordinary),
                'precise': str(read.precise),
                'generated_ddl': Dates._schema._create_table().query()[0],
                'schema': {x.name: x.data_type for x in
                           db.get_columns(Dates._meta.table_name)},
                'ordinary_roundtrip': read.ordinary == stamp,
                'precise_roundtrip': read.precise == stamp}
            results['date_precision']['raw_types'] = {}
            for sql_type in ('DATETIME(6)', 'TIMESTAMP(6)', 'TIMESTAMP'):
                table = 'raw_date_' + str(len(results['date_precision']['raw_types']))
                def roundtrip():
                    db.execute_sql('CREATE TABLE %s (id INTEGER PRIMARY KEY, '
                                   'value %s)' % (table, sql_type))
                    db.execute_sql('INSERT INTO %s VALUES (1, %%s)' % table,
                                   (stamp,))
                    return str(db.execute_sql('SELECT value FROM %s WHERE id=1' %
                                              table).fetchone()[0])
                results['date_precision']['raw_types'][sql_type] = observe(
                    roundtrip)
            results['date_precision']['literal_datetime6'] = observe(
                lambda: (db.execute_sql(
                    'INSERT INTO raw_date_0 VALUES '
                    "(2, '2020-01-02 03:04:05.123456')"),
                    str(db.execute_sql('SELECT value FROM raw_date_0 WHERE id=2'
                                       ).fetchone()[0]))[1])
            results['date_precision']['string_parameter_datetime6'] = observe(
                lambda: (db.execute_sql(
                    'INSERT INTO raw_date_0 VALUES (3, %s)',
                    (str(stamp),)),
                    str(db.execute_sql('SELECT value FROM raw_date_0 WHERE id=3'
                                       ).fetchone()[0]))[1])

            Records.insert_many([
                {'name': 'n1', 'data': {'a': {'b': 0}}},
                {'name': 'n2', 'data': {}},
                {'name': 'n3', 'data': {'a': 1}},
            ]).execute()
            def names(expr):
                return [x.name for x in Records.select().where(expr)
                        .order_by(Records.name)]
            results['regex'] = {
                'regexp_lower': observe(lambda: names(
                    Records.name.regexp('n[1,3]'))),
                'regexp_upper': observe(lambda: names(
                    Records.name.regexp('N[1,3]'))),
                'iregexp_upper': observe(lambda: names(
                    Records.name.iregexp('N[1,3]'))),
                'sql_regexp_upper': (Records.select().where(
                    Records.name.regexp('N[1,3]'))).sql()[0],
                'legacy_regexp_binary': observe(lambda: [r[0] for r in
                    db.execute_sql(
                        'SELECT name FROM records WHERE name REGEXP BINARY %s '
                        'ORDER BY name', ('N[1,3]',)).fetchall()]),
                'native_case_sensitive': observe(lambda: db.execute_sql(
                    "SELECT 'n1' ~ 'N[1,3]'").fetchone()[0]),
                'native_case_insensitive': observe(lambda: db.execute_sql(
                    "SELECT 'n1' ~* 'N[1,3]'").fetchone()[0]),
                'regexp_match_c': observe(lambda: db.execute_sql(
                    "SELECT regexp_match('n1', 'N[1,3]', 'c')"
                ).fetchone()[0]),
                'regexp_match_i': observe(lambda: db.execute_sql(
                    "SELECT regexp_match('n1', 'N[1,3]', 'i')"
                ).fetchone()[0]),
                'candidate_case_sensitive': observe(lambda: [r[0] for r in
                    db.execute_sql(
                        "SELECT name FROM records WHERE "
                        "regexp_match(name, %s, 'c') IS NOT NULL "
                        "ORDER BY name", ('N[1,3]',)).fetchall()]),
                'candidate_case_insensitive': observe(lambda: [r[0] for r in
                    db.execute_sql(
                        "SELECT name FROM records WHERE "
                        "regexp_match(name, %s, 'i') IS NOT NULL "
                        "ORDER BY name", ('N[1,3]',)).fetchall()]),
            }
            assert results['regex']['regexp_upper']['value'] == []
            assert results['regex']['iregexp_upper']['value'] == ['n1', 'n3']

            results['recursive_cte'] = {
                'plain': observe(lambda: db.execute_sql(
                    'WITH RECURSIVE seq(n) AS ('
                    'SELECT CAST(1 AS integer) UNION ALL '
                    'SELECT n + 1 FROM seq WHERE n < 3) '
                    'SELECT n FROM seq ORDER BY n').fetchall()),
                'cast_recursive': observe(lambda: db.execute_sql(
                    'WITH RECURSIVE seq(n) AS ('
                    'SELECT CAST(1 AS integer) UNION ALL '
                    'SELECT CAST(n + 1 AS integer) FROM seq WHERE n < 3) '
                    'SELECT n FROM seq ORDER BY n').fetchall()),
            }
            def orm_cast_recursive():
                base = (Records.select(Value(1).cast('integer').alias('n'))
                        .where(Records.id == 1).cte('seq', recursive=True))
                recursive = (Records.select(
                    (base.c.n + 1).cast('integer').alias('n'))
                    .from_(base).where(base.c.n < 3))
                cte = base + recursive
                return [row[0] for row in cte.select_from(cte.c.n).tuples()]
            results['recursive_cte']['orm_cast_recursive'] = observe(
                orm_cast_recursive)
            assert results['recursive_cte']['orm_cast_recursive']['value'] == [1, 2, 3]

            results['json'] = {}
            for label, original in [('missing_parent', {}),
                                    ('existing_parent', {'a': {'b': 0}}),
                                    ('scalar_parent', {'a': 1})]:
                item = Records.create(name=label, data=original)
                def do_update():
                    Records.update(data=Records.data['a']['b'].set(9)).where(
                        Records.id == item.id).execute()
                    return Records.get_by_id(item.id).data
                results['json'][label] = observe(do_update)
            results['json']['native_missing_parent'] = observe(
                lambda: db.execute_sql(
                    "SELECT JSON_SET('{}', '$.a.b', 9)").fetchone()[0])
            assert results['json']['missing_parent']['value'] == {}
            assert results['json']['existing_parent']['value'] == {'a': {'b': 9}}
            assert results['json']['scalar_parent']['value'] == {'a': 1}

        output = Path(__file__).resolve().parent / 'results' / \
            'official_mysql_remaining_boundaries_2026-12-12.json'
        output.write_text(json.dumps(results, ensure_ascii=False, indent=2,
                                     default=str) + '\n', encoding='utf-8')
        print(json.dumps(results, ensure_ascii=False, indent=2, default=str))
        print('RESULT', output)
    finally:
        if created_db:
            system_sql('mysql',
                       "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = '%s' AND pid <> pg_backend_pid()" % name)
            system_sql('mysql', 'DROP DATABASE `%s`' % name)
        if created_role:
            system_sql('mysql', 'DROP USER %s' % role)


if __name__ == '__main__':
    main()
