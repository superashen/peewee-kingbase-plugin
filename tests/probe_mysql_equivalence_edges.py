"""Check semantics hidden by upstream SQL/text-shape assertions.

Uses a disposable MySQL-mode KingbaseES role/database and public plugin APIs.
Run with the same PEEWEE_CLEAN_SOURCE/PYTHONPATH as run_official_plugin_suite.py.
"""

import json
import secrets
import sys
from pathlib import Path

from peewee import IntegerField
from playhouse.postgres_ext import BinaryJSONField
from playhouse.migrate import migrate
from peewee_kingbase import create_database
from peewee_kingbase.playhouse.kingbase_migrate import migrator_for
from peewee_kingbase.playhouse.kingbase_reflection import KingbaseIntrospector

from run_official_plugin_suite import system_sql


def main():
    suffix = secrets.token_hex(5)
    role, name = 'kbp_' + suffix, 'kbpdb_' + suffix
    password = secrets.token_urlsafe(24)
    created_role = created_db = False
    result = {}
    try:
        assert system_sql('mysql', 'SHOW database_mode').lower() == 'mysql'
        system_sql('mysql', "CREATE USER %s WITH LOGIN PASSWORD '%s'" %
                   (role, password))
        created_role = True
        system_sql('mysql', 'CREATE DATABASE `%s` OWNER %s' % (name, role))
        created_db = True
        db = create_database(name, mode='mysql', host='127.0.0.1',
                             port=54323, user=role, password=password)
        with db.connection_context():
            result['sql_mode'] = db.execute_sql('SHOW sql_mode').fetchone()[0]
            db.execute_sql('CREATE TABLE equiv_views '
                           '(id INTEGER PRIMARY KEY, content VARCHAR(30), '
                           'status INTEGER, ts INTEGER)')
            db.execute_sql("INSERT INTO equiv_views VALUES "
                           "(1, 'visible', 1, 2), (2, 'deleted', 9, 1)")
            db.execute_sql('CREATE VIEW equiv_visible AS SELECT content, ts '
                           'FROM equiv_views WHERE status = 1 ORDER BY ts DESC')
            views = {v.name: v.sql for v in db.get_views()}
            columns = [col.name for col in db.get_columns('equiv_visible')]
            rows = db.execute_sql('SELECT content, ts FROM equiv_visible').fetchall()
            result['view'] = {'found': 'equiv_visible' in views,
                              'columns': columns, 'rows': rows,
                              'definition': views.get('equiv_visible')}
            assert result['view']['found']
            assert columns == ['content', 'ts']
            assert rows == [('visible', 2)]

            db.execute_sql('CREATE TABLE equiv_type '
                           '(id INTEGER PRIMARY KEY, value TEXT)')
            db.execute_sql("INSERT INTO equiv_type VALUES (1, '123')")
            migrate(migrator_for(db).alter_column_type(
                'equiv_type', 'value', IntegerField()))
            col = {c.name: c for c in db.get_columns('equiv_type')}['value']
            value = db.execute_sql('SELECT value FROM equiv_type').fetchone()[0]
            result['type_migration'] = {'data_type': col.data_type,
                                        'value': value}
            assert col.data_type.lower() in ('int', 'integer')
            assert value == 123

            db.execute_sql('CREATE TABLE equiv_gin (id INTEGER PRIMARY KEY)')
            migrate(migrator_for(db).add_column(
                'equiv_gin', 'metadata',
                BinaryJSONField(index=True, null=True)))
            indexes = [idx.name for idx in db.get_indexes('equiv_gin')]
            result['jsonb_index'] = {'indexes': indexes}
            assert 'equiv_gin_metadata' in indexes

            db.execute_sql('CREATE TABLE equiv_partial '
                           '(id INTEGER PRIMARY KEY, value INTEGER)')
            db.execute_sql('CREATE INDEX equiv_partial_pos '
                           'ON equiv_partial (value) WHERE value > 0')
            metadata = KingbaseIntrospector.from_database(db).introspect(
                table_names=['equiv_partial'])
            unhandled = metadata.unhandled_indexes('equiv_partial')
            result['partial_index'] = {
                'column_index': metadata.columns['equiv_partial']['value'].index,
                'unhandled': [idx.name for idx in unhandled],
                'unhandled_sql': [idx.sql for idx in unhandled]}
            result['partial_index']['predicate_preserved'] = (
                not result['partial_index']['column_index'] and
                'equiv_partial_pos' in result['partial_index']['unhandled'] and
                any('WHERE' in (sql or '').upper() for sql in
                    result['partial_index']['unhandled_sql']))
            result['partial_index']['public_index_sql_omitted'] = all(
                idx.sql is None for idx in db.get_indexes('equiv_partial'))
            generated = KingbaseIntrospector.from_database(db).generate_models(
                table_names=['equiv_partial'])['equiv_partial']
            result['partial_index']['generated_field_index'] = (
                generated._meta.fields['value'].index)
            assert result['partial_index']['predicate_preserved']
            assert result['partial_index']['public_index_sql_omitted']
            assert not result['partial_index']['generated_field_index']

            db.execute_sql('CREATE TABLE equiv_required '
                           '(id INTEGER PRIMARY KEY, value INTEGER NOT NULL)')
            db.execute_sql('INSERT INTO equiv_required VALUES (1, NULL)')
            default_value = db.execute_sql(
                'SELECT value FROM equiv_required WHERE id = 1').fetchone()[0]
            combined = result['sql_mode'].strip() + ',STRICT_ALL_TABLES'
            try:
                db.execute_sql('SET sql_mode = %s', (combined,))
            except Exception as exc:
                combined_error = type(exc).__name__
                db.rollback()
            else:
                combined_error = None
            # The standalone strict setting is the configuration comparator;
            # whether it may replace other configured modes is a deployment
            # decision, not an adapter default.
            db.execute_sql('SET sql_mode = %s', ('STRICT_ALL_TABLES',))
            try:
                strict_value = db.execute_sql('SHOW sql_mode').fetchone()[0]
                try:
                    db.execute_sql('INSERT INTO equiv_required VALUES (2, NULL)')
                except Exception as exc:
                    strict_error = type(exc).__name__
                else:
                    strict_error = None
            finally:
                db.rollback()
            result['not_null'] = {
                'default_insert_value': default_value,
                'strict_sql_mode': strict_value,
                'strict_insert_error': strict_error,
                'combined_mode_supported': combined_error is None,
                'combined_mode_error': combined_error}
            assert strict_error is not None

            db.execute_sql('CREATE TABLE equiv_migrated '
                           '(id INTEGER PRIMARY KEY, value INTEGER)')
            db.execute_sql('INSERT INTO equiv_migrated VALUES (1, 7)')
            migrate(migrator_for(db).add_not_null('equiv_migrated', 'value'))
            try:
                db.execute_sql('INSERT INTO equiv_migrated VALUES (2, NULL)')
            except Exception as exc:
                migrated_error = type(exc).__name__
            else:
                migrated_error = None
            result['not_null']['migrated_column_insert_error'] = migrated_error
            assert migrated_error is not None
        output = Path(__file__).resolve().parent / 'results' / \
            'official_mysql_equivalence_semantics_2026-12-12.json'
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) +
                          '\n', encoding='utf-8')
        print(output)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    finally:
        if created_db:
            system_sql('mysql', 'SELECT pg_terminate_backend(pid) '
                       'FROM pg_stat_activity WHERE datname = %s AND '
                       'pid <> pg_backend_pid()' % "'%s'" % name)
            system_sql('mysql', 'DROP DATABASE `%s`' % name)
        if created_role:
            system_sql('mysql', 'DROP USER %s' % role)


if __name__ == '__main__':
    sys.exit(main())
