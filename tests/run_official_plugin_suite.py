"""Run unmodified Peewee tests against a plugin database in an isolated DB.

The official suite has no Kingbase backend switch. This harness preloads its
test base with a plugin database; it does not change any upstream source file.
Each invocation creates and drops a random, non-superuser role and database.
"""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import types
import unittest

from peewee_kingbase import create_database
import peewee

from mysql_applicability import SKIP_REASONS
from mysql_equivalence import (apply_branch_profile,
                               apply_branch_profile_for_cases,
                               apply_date_field_mode_branch,
                               apply_entry_profile, PLUGIN_ONLY_SKIP_REASONS,
                               target_ids)
from oracle_equivalence import (ENTRY_IDS as ORACLE_ENTRY_IDS,
                                apply_entry_profile as apply_oracle_entry)
from oracle_boundaries import OracleBoundaryTests
from oracle_applicability import SKIP_REASONS as ORACLE_SKIP_REASONS
from sqlserver_equivalence import (
    apply_entry_profile as apply_sqlserver_entry,
    close_entry_pools as close_sqlserver_entry_pools,
    target_ids as sqlserver_entry_ids)
from sqlserver_boundaries import SQLServerBoundaryTests
from sqlserver_applicability import SKIP_REASONS as SQLSERVER_SKIP_REASONS


ROOT = Path(os.environ['PEEWEE_CLEAN_SOURCE']).resolve()
if Path(peewee.__file__).resolve() != ROOT / 'peewee.py':
    raise RuntimeError('official suite must import the unmodified Peewee source')
CLIENTS = {
    'mysql': (54323, '/home/wang/KES-V9R3C18-MySQL/Server/bin/ksql'),
    'oracle': (54324, '/home/wang/KES-V9R2C16-Oracle/Server/bin/ksql'),
    'sqlserver': (54325, '/home/wang/KES-V9R4C19-SQLServer/Server/bin/ksql'),
}


def system_sql(mode, sql):
    port, client = CLIENTS[mode]
    admin_db = 'master' if mode == 'sqlserver' else 'template1'
    result = subprocess.run(
        [client, '-h', '/tmp', '-p', str(port), '-U', 'system',
         '-d', admin_db, '-v', 'ON_ERROR_STOP=1', '-Atq'],
        input=sql, text=True, capture_output=True, check=False)
    if result.returncode:
        # Do not echo SQL: it can contain the temporary password.
        raise RuntimeError('admin SQL failed in %s mode' % mode)
    return result.stdout.strip()


def load_upstream_tests(mode, db):
    """Inject only the database fixture before importing official test files."""
    pkg = types.ModuleType('tests')
    pkg.__path__ = [str(ROOT / 'tests')]
    pkg.__package__ = 'tests'
    pkg.__file__ = str(ROOT / 'tests' / '__init__.py')
    sys.modules['tests'] = pkg
    spec = importlib.util.spec_from_file_location(
        'tests.base', ROOT / 'tests' / 'base.py')
    base = importlib.util.module_from_spec(spec)
    sys.modules['tests.base'] = base
    spec.loader.exec_module(base)

    # Preserve all upstream feature flags, but route its shared fixture and
    # new_connection() factory through the selected plugin dialect.
    base.db = db
    base.TestModel._meta.set_database(db)
    for cls in (base.DatabaseTestCase, base.ModelDatabaseTestCase,
                base.ModelTestCase):
        cls.database = db

    original_loader = base.db_loader
    def plugin_loader(engine, name='peewee_test', db_class=None, **params):
        if db_class is None and engine in ('postgres', 'postgresql'):
            # The upstream suite normally asks for literal "peewee_test";
            # route it to this invocation's disposable database too.
            options = dict(db.connect_params)
            options.update(params)
            return create_database(db.database, mode=mode, **options)
        return original_loader(engine, name, db_class, **params)
    base.db_loader = plugin_loader

    init_spec = importlib.util.spec_from_file_location(
        'tests', ROOT / 'tests' / '__init__.py',
        submodule_search_locations=[str(ROOT / 'tests')])
    pkg.__spec__ = init_spec
    init_spec.loader.exec_module(pkg)
    return pkg


def _iter_cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _iter_cases(item)
        else:
            yield item


def apply_applicability(suite, skip_reasons, label, require_all=False):
    """Skip only named, reviewed tests in an opt-in applicability profile."""
    seen = set()
    for case in _iter_cases(suite):
        reason = skip_reasons.get(case.id())
        if reason is None:
            continue
        method_name = case._testMethodName
        method = getattr(case, method_name)
        setattr(case, method_name, unittest.skip(reason)(method))
        seen.add(case.id())
    if require_all and seen != set(skip_reasons):
        missing = sorted(set(skip_reasons) - seen)
        raise RuntimeError('%s applicability cases missing: %s' %
                           (label, missing))
    return len(seen)


def apply_plugin_empty_insert_assertion(mode):
    """Choose the upstream SQL-shape expectation by KES mode, not MRO.

    The original test branches on ``isinstance(db, PostgresqlDatabase)``.
    Kingbase dialects deliberately no longer inherit that unrelated class,
    while the test must still assert the complete generated INSERT string.
    """
    from tests import sql as upstream_sql

    def test_empty(self):
        class Empty(upstream_sql.TestModel):
            pass
        expected = ('INSERT INTO "empty" () VALUES ()' if mode == 'mysql'
                    else 'INSERT INTO "empty" DEFAULT VALUES '
                         'RETURNING "empty"."id"')
        for query in (Empty.insert(), Empty.insert({}), Empty.insert([])):
            self.assertSQL(query, expected, [])

    upstream_sql.TestInsertQuery.test_empty = test_empty


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=CLIENTS)
    parser.add_argument('--module', action='append', default=[])
    parser.add_argument('--mysql-applicability', action='store_true',
                        help='apply the reviewed MySQL-only skip list; '
                             'omit this flag for the unchanged raw result')
    parser.add_argument('--mysql-plugin-applicability', action='store_true',
                        help='full MySQL run with reviewed skips, plugin public '
                             'entries and MySQL assertion branches; keep raw '
                             'official results unchanged')
    parser.add_argument('--oracle-applicability', action='store_true',
                        help='use Oracle public entries and six reviewed '
                             'native-behavior skips; raw result is unchanged')
    parser.add_argument('--mysql-equivalence', choices=('entry', 'branch'),
                        help='run the reviewed 45 or 26 raw failures with '
                             'test-only fixture/selection corrections')
    parser.add_argument('--mysql-db-strict', action='store_true',
                        help='set STRICT_ALL_TABLES on the disposable test '
                             'database before opening any plugin connection')
    parser.add_argument('--oracle-equivalence', action='store_true',
                        help='rerun five Oracle failures through public '
                             'reflection/pool entries and a valid upsert fixture')
    parser.add_argument('--oracle-boundaries', action='store_true',
                        help='run five Oracle native-behavior/core-function '
                             'probes in a disposable database')
    parser.add_argument('--sqlserver-equivalence', action='store_true',
                        help='rerun 36 SQL Server failures with plugin '
                             'migration, reflection and pool entrypoints')
    parser.add_argument('--sqlserver-boundaries', action='store_true',
                        help='run SQL Server value and schema boundary probes')
    parser.add_argument('--sqlserver-applicability', action='store_true',
                        help='use SQL Server public entries and reviewed '
                             'PostgreSQL-only skips; raw result is unchanged')
    parser.add_argument('--result-json', type=Path,
                        help='write per-case outcomes, including an unfiltered run')
    args = parser.parse_args()
    mode = args.mode
    if args.mysql_applicability and mode != 'mysql':
        parser.error('--mysql-applicability is only valid for mysql')
    if args.mysql_plugin_applicability and mode != 'mysql':
        parser.error('--mysql-plugin-applicability is only valid for mysql')
    if args.mysql_plugin_applicability and (
            args.module or args.mysql_applicability or args.mysql_equivalence or
            args.oracle_applicability or args.oracle_equivalence or
            args.oracle_boundaries or args.sqlserver_equivalence or
            args.sqlserver_boundaries or args.sqlserver_applicability):
        parser.error('--mysql-plugin-applicability is a standalone profile')
    if args.oracle_applicability and mode != 'oracle':
        parser.error('--oracle-applicability is only valid for oracle')
    if (args.sqlserver_equivalence or args.sqlserver_boundaries or
            args.sqlserver_applicability) and mode != 'sqlserver':
        parser.error('SQL Server profiles are only valid for sqlserver')
    if args.mysql_equivalence and mode != 'mysql':
        parser.error('--mysql-equivalence is only valid for mysql')
    if args.mysql_db_strict and mode != 'mysql':
        parser.error('--mysql-db-strict is only valid for mysql')
    if args.mysql_equivalence and (args.module or args.mysql_applicability):
        parser.error('--mysql-equivalence cannot combine with --module or '
                     '--mysql-applicability')
    if args.oracle_equivalence and mode != 'oracle':
        parser.error('--oracle-equivalence is only valid for oracle')
    if (args.oracle_equivalence or args.oracle_boundaries) and mode != 'oracle':
        parser.error('Oracle profiles are only valid for oracle')
    if (args.oracle_equivalence or args.oracle_boundaries) and (
            args.module or args.mysql_applicability or args.mysql_equivalence or
            args.oracle_applicability):
        parser.error('Oracle profiles cannot combine with other filters')
    if args.oracle_equivalence and args.oracle_boundaries:
        parser.error('choose one Oracle profile')
    if args.sqlserver_equivalence and (
            args.module or args.mysql_applicability or args.mysql_equivalence or
            args.oracle_applicability or args.oracle_equivalence or
            args.oracle_boundaries or args.sqlserver_applicability):
        parser.error('--sqlserver-equivalence cannot combine with other filters')
    if args.sqlserver_boundaries and (
            args.module or args.mysql_applicability or args.mysql_equivalence or
            args.oracle_applicability or args.oracle_equivalence or
            args.oracle_boundaries or args.sqlserver_equivalence or
            args.sqlserver_applicability):
        parser.error('--sqlserver-boundaries cannot combine with other filters')
    if args.sqlserver_applicability and (
            args.module or args.mysql_applicability or args.mysql_equivalence or
            args.oracle_applicability or args.oracle_equivalence or
            args.oracle_boundaries or args.sqlserver_equivalence or
            args.sqlserver_boundaries):
        parser.error('--sqlserver-applicability cannot combine with other filters')
    if args.oracle_applicability and args.mysql_equivalence:
        parser.error('choose one applicability/equivalence profile')
    port, _ = CLIENTS[mode]
    suffix = secrets.token_hex(5)
    role = 'kbp_' + suffix
    database = 'kbpdb_' + suffix
    password = secrets.token_urlsafe(24)
    quote = '`' if mode == 'mysql' else '"'
    dname = quote + database + quote
    # Kingbase's three modes use the PostgreSQL wire protocol. Peewee's
    # native MySQL backend opens PyMySQL sockets and cannot exercise this
    # plugin. Its PostgreSQL suite is a broad regression, not a mode-specific
    # conformance oracle; mode-specific behavior is checked separately.
    os.environ['PEEWEE_TEST_BACKEND'] = 'postgres'
    os.environ['PEEWEE_TEST_VERBOSITY'] = '1'
    if mode == 'oracle':
        # Match the historical Oracle compatibility suite's UTC fixture.
        os.environ['TZ'] = 'UTC'
        os.environ['PGTZ'] = 'UTC'
        time.tzset()
    created_role = created_db = False
    try:
        actual = system_sql(mode, 'SHOW database_mode')
        if actual.lower() != mode:
            raise RuntimeError('instance mode mismatch')
        system_sql(mode, "CREATE USER %s WITH LOGIN PASSWORD '%s'" %
                   (role, password))
        created_role = True
        system_sql(mode, 'CREATE DATABASE %s OWNER %s' % (dname, role))
        created_db = True
        if args.mysql_db_strict:
            system_sql(mode, "ALTER DATABASE %s SET sql_mode = 'STRICT_ALL_TABLES'" %
                       dname)
        db = create_database(database, mode=mode, host='127.0.0.1',
                             port=port, user=role, password=password)
        if args.mysql_db_strict:
            db.connect()
            effective_mode = db.execute_sql('SHOW sql_mode').fetchone()[0]
            if effective_mode != 'STRICT_ALL_TABLES':
                raise RuntimeError('disposable database strict mode was not inherited')
            db.close()
            print('MYSQL DISPOSABLE DATABASE: sql_mode=%s on a fresh connection' %
                  effective_mode, flush=True)
        print('OFFICIAL PLUGIN SUITE %s: disposable database ready' % mode,
              flush=True)
        upstream = load_upstream_tests(mode, db)
        loader = unittest.TestLoader()
        selected_ids = None
        if args.oracle_applicability:
            apply_oracle_entry(db)
        if args.sqlserver_applicability:
            apply_sqlserver_entry(db)
        if (args.mysql_plugin_applicability or args.oracle_applicability or
                args.sqlserver_applicability):
            apply_plugin_empty_insert_assertion(mode)
        if args.mysql_plugin_applicability:
            apply_entry_profile(db)
            # JSON null fixtures are initialized at class scope, so their
            # backend flags must remain consistent throughout the module.
            # The models module has other tests that already pass with the
            # upstream PostgreSQL branch; switch only its reviewed cases.
            from tests import models as upstream_models
            model_flags = (upstream_models.IS_MYSQL,
                           upstream_models.IS_POSTGRESQL)
            apply_branch_profile()
            upstream_models.IS_MYSQL, upstream_models.IS_POSTGRESQL = model_flags
        if args.mysql_equivalence:
            raw_path = Path(__file__).resolve().parent / 'results' / \
                'official_full_2026-12-12.json'
            raw_mysql = json.loads(raw_path.read_text(encoding='utf-8'))[
                'modes']['mysql']
            selected_ids = target_ids(raw_mysql, args.mysql_equivalence)
            if args.mysql_equivalence == 'entry':
                apply_entry_profile(db)
            else:
                apply_branch_profile()
            suite = loader.loadTestsFromNames(selected_ids)
            print('OFFICIAL PLUGIN SUITE mysql: equivalence=%s cases=%d' %
                  (args.mysql_equivalence, len(selected_ids)), flush=True)
        elif args.oracle_equivalence:
            raw_path = Path(__file__).resolve().parent / 'results' / \
                'official_full_2026-12-12.json'
            selected_ids = list(ORACLE_ENTRY_IDS)
            apply_oracle_entry(db)
            suite = loader.loadTestsFromNames(selected_ids)
            print('OFFICIAL PLUGIN SUITE oracle: equivalence=entry cases=%d' %
                  len(selected_ids), flush=True)
        elif args.oracle_boundaries:
            raw_path = Path(__file__).resolve().parent / 'results' / \
                'official_full_2026-12-12.json'
            OracleBoundaryTests.database = db
            suite = loader.loadTestsFromTestCase(OracleBoundaryTests)
            selected_ids = [case.id() for case in _iter_cases(suite)]
            print('ORACLE BOUNDARY PROBES: cases=%d' % len(selected_ids),
                  flush=True)
        elif args.sqlserver_equivalence:
            raw_path = Path(__file__).resolve().parent / 'results' / \
                'official_full_2026-12-12.json'
            raw = json.loads(raw_path.read_text(encoding='utf-8'))[
                'modes']['sqlserver']
            selected_ids = sqlserver_entry_ids(raw)
            apply_sqlserver_entry(db)
            suite = loader.loadTestsFromNames(selected_ids)
            print('OFFICIAL PLUGIN SUITE sqlserver: equivalence=entry cases=%d' %
                  len(selected_ids), flush=True)
        elif args.sqlserver_boundaries:
            raw_path = Path(__file__).resolve().parent / 'results' / \
                'official_full_2026-12-12.json'
            SQLServerBoundaryTests.database = db
            suite = loader.loadTestsFromTestCase(SQLServerBoundaryTests)
            selected_ids = [case.id() for case in _iter_cases(suite)]
            print('SQLSERVER BOUNDARY PROBES: cases=%d' % len(selected_ids),
                  flush=True)
        elif args.module:
            suite = loader.loadTestsFromNames(
                [('tests.' + x if not x.startswith('tests.') else x)
                 for x in args.module])
            selected_ids = [case.id() for case in _iter_cases(suite)]
            raw_path = Path(__file__).resolve().parent / 'results' / \
                'official_full_2026-12-12.json'
        else:
            suite = loader.loadTestsFromModule(upstream)
            if args.result_json:
                selected_ids = [case.id() for case in _iter_cases(suite)]
                raw_path = args.result_json
        if args.mysql_plugin_applicability:
            raw_path = Path(__file__).resolve().parent / 'results' / \
                'official_full_2026-12-12.json'
            raw_mysql = json.loads(raw_path.read_text(encoding='utf-8'))[
                'modes']['mysql']
            branches = target_ids(raw_mysql, 'branch')
            switched = apply_branch_profile_for_cases(suite, branches)
            apply_date_field_mode_branch(suite, db)
            print('OFFICIAL PLUGIN SUITE mysql: scoped assertion cases=%d' %
                  switched, flush=True)
        if args.mysql_applicability or args.mysql_plugin_applicability:
            mysql_skips = dict(SKIP_REASONS)
            if args.mysql_plugin_applicability:
                mysql_skips.update(PLUGIN_ONLY_SKIP_REASONS)
            applied = apply_applicability(
                suite, mysql_skips, 'MySQL', require_all=not args.module)
            print('OFFICIAL PLUGIN SUITE mysql: applicability skips=%d, '
                  'public_entry=%s, mysql_branches=%s' %
                  (applied, args.mysql_plugin_applicability,
                   args.mysql_plugin_applicability), flush=True)
            if args.mysql_plugin_applicability:
                selected_ids = [case.id() for case in _iter_cases(suite)]
                raw_path = Path(__file__).resolve().parent / 'results' / \
                    'official_full_2026-12-12.json'
        if args.oracle_applicability:
            applied = apply_applicability(
                suite, ORACLE_SKIP_REASONS, 'Oracle',
                require_all=not args.module)
            print('OFFICIAL PLUGIN SUITE oracle: applicability skips=%d' %
                  applied, flush=True)
            selected_ids = [case.id() for case in _iter_cases(suite)]
            raw_path = Path(__file__).resolve().parent / 'results' / \
                'official_full_2026-12-12.json'
        if args.sqlserver_applicability:
            applied = apply_applicability(
                suite, SQLSERVER_SKIP_REASONS, 'SQL Server', require_all=True)
            print('OFFICIAL PLUGIN SUITE sqlserver: applicability skips=%d' %
                  applied, flush=True)
            selected_ids = [case.id() for case in _iter_cases(suite)]
            raw_path = Path(__file__).resolve().parent / 'results' / \
                'official_full_2026-12-12.json'
        result = unittest.TextTestRunner(verbosity=1).run(suite)
        if args.result_json:
            # unittest replaces executed suite slots with None to release
            # references, so use the pre-run manifest for successful cases.
            by_id = {test_id: {'id': test_id, 'status': 'passed'}
                     for test_id in selected_ids}
            for cases, status in ((result.failures, 'failed'),
                                  (result.errors, 'error'),
                                  (result.skipped, 'skipped')):
                for case, detail in cases:
                    by_id[case.id()] = {'id': case.id(), 'status': status,
                                        'detail': detail}
            payload = {
                'source': ('plugin-specific boundary probes' if
                           (args.oracle_boundaries or args.sqlserver_boundaries) else
                           'unmodified Peewee 4.2.6 test methods'),
                'baseline': str(raw_path),
                'profile': ('mysql-plugin-applicability' if
                            args.mysql_plugin_applicability else
                            'sqlserver-applicability' if args.sqlserver_applicability
                            else 'sqlserver-boundaries' if args.sqlserver_boundaries
                            else 'sqlserver-entry' if args.sqlserver_equivalence else
                            'oracle-applicability' if args.oracle_applicability
                            else 'oracle-boundaries' if args.oracle_boundaries else
                            'oracle-entry' if args.oracle_equivalence else
                            args.mysql_equivalence if args.mysql_equivalence
                            else 'selected-modules' if args.module else
                            'unfiltered'),
                'changes': ('MySQL public entry, MySQL assertions, reviewed '
                            'skips and disposable database settings' if
                            args.mysql_plugin_applicability else
                            'SQL Server public entry and reviewed skips' if
                            args.sqlserver_applicability else
                            'Oracle public entry and reviewed skips' if
                            args.oracle_applicability else
                            'new test-only probes' if args.oracle_boundaries
                            else 'disposable database strict sql_mode' if
                            args.mysql_db_strict and args.module
                            else 'test fixture or branch selection only'),
                'run': result.testsRun,
                'passed': sum(x['status'] == 'passed' for x in by_id.values()),
                'failed': len(result.failures), 'errors': len(result.errors),
                'skipped': len(result.skipped),
                'outcomes': [by_id[test_id] for test_id in selected_ids],
            }
            args.result_json.parent.mkdir(parents=True, exist_ok=True)
            args.result_json.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + '\n',
                encoding='utf-8')
        print('OFFICIAL PLUGIN SUITE %s: run=%d failed=%d errors=%d skipped=%d' %
              (mode, result.testsRun, len(result.failures),
               len(result.errors), len(result.skipped)), flush=True)
        return 0 if result.wasSuccessful() else 1
    finally:
        cleanup_errors = []
        if args.sqlserver_equivalence or args.sqlserver_applicability:
            try:
                close_sqlserver_entry_pools()
            except Exception as exc:
                cleanup_errors.append('pooled connection cleanup: %s' % exc)
        if 'db' in locals():
            try:
                db.close()
            except Exception as exc:
                cleanup_errors.append('shared connection cleanup: %s' % exc)
        if created_db:
            try:
                system_sql(mode,
                           "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                           "WHERE datname = '%s' AND pid <> pg_backend_pid()" %
                           database)
                system_sql(mode, 'DROP DATABASE %s' % dname)
            except Exception as exc:
                cleanup_errors.append(str(exc))
        if created_role:
            try:
                system_sql(mode, 'DROP USER %s' % role)
            except Exception as exc:
                cleanup_errors.append(str(exc))
        if cleanup_errors:
            raise RuntimeError('cleanup errors in %s mode: %s' %
                               (mode, '; '.join(cleanup_errors)))
        print('OFFICIAL PLUGIN SUITE %s: disposable resources removed' % mode,
              flush=True)


if __name__ == '__main__':
    sys.exit(main())
