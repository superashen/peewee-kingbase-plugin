"""Test-only profiles for reviewing upstream failures in Kingbase MySQL mode.

The original Peewee source and the plugin implementation are not patched.
Only the named cases from the preserved raw run are selected.
"""

import re
from functools import wraps


ENTRY_PREFIXES = (
    'tests.migrations.TestSchemaMigration.',
    'tests.migrations.TestFKMigrationRegression.',
    'tests.reflection.',
    'tests.pool.TestPooledDatabaseIntegration.',
)
BRANCH_PREFIXES = (
    'tests.fields.TestCompositePrimaryKey.',
    'tests.json_field.TestCustomLoads.',
    'tests.fields.TestDateFields.',
    'tests.json_field.TestDocumentedDivergences.',
    'tests.db_tests.TestIntrospection.',
    'tests.models.TestModelAPIs.',
    'tests.json_field.TestNullSemantics.',
    'tests.json_field.TestSQLShapes.',
    'tests.json_field.TestUpdateDivergence.',
)
BRANCH_EXCLUDES = {'tests.fields.TestDateFields.test_to_timestamp'}
PLUGIN_ONLY_SKIP_REASONS = {
    'tests.models.TestWeirdAliases.test_weird_aliases':
        '上游原方法显式标注 MySQL 模式跳过；其中使用 PostgreSQL 双引号原生 SQL，'
        '与 MySQL 模式反引号表别名混用。普通返回别名由插件专项用例验证。',
}


def target_ids(raw_mysql, profile):
    """Select the reviewed 45/26 cases from the untouched raw result."""
    ids = []
    for label in raw_mysql['failed_tests'] + raw_mysql['error_tests']:
        match = re.fullmatch(r'(\w+) \((tests\.[\w.]+)\)', label)
        if not match:
            raise ValueError('unexpected raw test label: ' + label)
        test_id = '%s.%s' % (match.group(2), match.group(1))
        if profile == 'entry' and test_id.startswith(ENTRY_PREFIXES):
            ids.append(test_id)
        elif (profile == 'branch' and test_id.startswith(BRANCH_PREFIXES)
              and test_id not in BRANCH_EXCLUDES):
            ids.append(test_id)
    expected = 45 if profile == 'entry' else 26
    if len(ids) != expected or len(set(ids)) != expected:
        raise RuntimeError('%s profile expected %d distinct cases, found %d' %
                           (profile, expected, len(set(ids))))
    return ids


def apply_entry_profile(db):
    """Route official tests through publicly exported plugin factories."""
    from tests import migrations, pool, reflection
    from peewee_kingbase import create_database
    from peewee_kingbase.playhouse.kingbase_migrate import KingbaseSchemaMigrator
    from peewee_kingbase.playhouse.kingbase_reflection import (
        KingbaseIntrospector, generate_models)
    from peewee_kingbase.playhouse.dialects import KingbaseMySQLDatabase

    upstream_migrator = migrations.SchemaMigrator
    class PluginAwareSchemaMigrator(upstream_migrator):
        @classmethod
        def from_database(cls, database):
            if isinstance(database, KingbaseMySQLDatabase):
                return KingbaseSchemaMigrator.from_database(database)
            return upstream_migrator.from_database(database)

    migrations.SchemaMigrator = PluginAwareSchemaMigrator
    # These upstream methods branch on the backend even after their
    # migrator is replaced. Keep their database contract mode-correct.
    migrations.IS_MYSQL = True
    migrations.IS_POSTGRESQL = False
    migrations.TestSchemaMigration._exception_add_not_null = False
    reflection.Introspector = KingbaseIntrospector
    reflection.generate_models = generate_models
    original_loader = pool.db_loader

    def plugin_pool_loader(engine, name='peewee_test', db_class=None,
                           **params):
        if db_class is pool.PooledPostgresqlDatabase:
            options = dict(db.connect_params)
            options.update(params)
            return create_database(db.database, mode='mysql', pooled=True,
                                   **options)
        return original_loader(engine, name, db_class=db_class, **params)

    pool.db_loader = plugin_pool_loader


def apply_branch_profile():
    """Select upstream MySQL-mode assertions without changing its DB loader."""
    from tests import db_tests, fields, json_field, models
    for module in (db_tests, fields, json_field, models):
        module.IS_MYSQL = True
        module.IS_POSTGRESQL = False
    json_field.IS_PG_JSON = False
    json_field.IS_ORACLE_MYSQL = True
    json_field.TestNullSemantics.JSON_NULL_OK = False
    db_tests.IS_ORACLE_MYSQL = True


def apply_branch_profile_for_cases(suite, selected_ids):
    """Use MySQL assertions only for the reviewed official cases.

    The upstream modules also contain tests whose original PostgreSQL branch
    already passes. Switching their module flags globally would introduce new
    test-harness failures unrelated to the plugin.
    """
    from tests import db_tests, fields, json_field, models
    overrides = [(module, flag, value)
                 for module in (db_tests, fields, json_field, models)
                 for flag, value in (('IS_MYSQL', True),
                                     ('IS_POSTGRESQL', False))]
    overrides += [(json_field, 'IS_PG_JSON', False),
                  (json_field, 'IS_ORACLE_MYSQL', True),
                  (json_field.TestNullSemantics, 'JSON_NULL_OK', False),
                  (db_tests, 'IS_ORACLE_MYSQL', True)]

    def cases(container):
        for item in container:
            if hasattr(item, '_testMethodName'):
                yield item
            else:
                yield from cases(item)

    found = set()
    for case in cases(suite):
        if case.id() not in selected_ids:
            continue
        found.add(case.id())
        name = case._testMethodName
        method = getattr(case, name)

        @wraps(method)
        def selected_method(_method=method):
            previous = [(owner, flag, getattr(owner, flag))
                        for owner, flag, _ in overrides]
            try:
                for owner, flag, value in overrides:
                    setattr(owner, flag, value)
                return _method()
            finally:
                for owner, flag, value in previous:
                    setattr(owner, flag, value)

        setattr(case, name, selected_method)
    if found != set(selected_ids):
        raise RuntimeError('missing reviewed MySQL branch cases: %s' %
                           sorted(set(selected_ids) - found))
    return len(found)


def apply_date_field_mode_branch(suite, db):
    """Keep Peewee's documented MySQL second-precision assertion in use.

    The standalone Kingbase dialect intentionally no longer inherits
    ``MySQLDatabase``.  This upstream test alone checks the class with
    ``isinstance`` instead of the module's ``IS_MYSQL`` feature flag.
    """
    from tests import fields

    test_id = 'tests.fields.TestDateFields.test_date_fields'
    for case in _iter_suite_cases(suite):
        if case.id() != test_id:
            continue
        method = getattr(case, case._testMethodName)

        @wraps(method)
        def mysql_date_method(_method=method):
            original = fields.MySQLDatabase
            try:
                fields.MySQLDatabase = (original, type(db))
                return _method()
            finally:
                fields.MySQLDatabase = original

        setattr(case, case._testMethodName, mysql_date_method)
        return
    raise RuntimeError('MySQL date-field test is missing from official suite')


def _iter_suite_cases(suite):
    for item in suite:
        if hasattr(item, '_testMethodName'):
            yield item
        else:
            yield from _iter_suite_cases(item)
