"""Read/write boundary checks against disposable objects on the three instances.

Run with unmodified Peewee 4.2.6 on PYTHONPATH and the KINGBASE_* test
environment. The JSON output contains no credentials.
"""

import asyncio
import datetime
import decimal
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import MethodType
from uuid import UUID, uuid4

from peewee import ForeignKeyField, IntegerField, TextField
from peewee_kingbase import create_database
from smoke_clean_peewee import settings
from run_issue_26_31_live import TYPE_CASTS


RESULT = Path(__file__).resolve().parent / 'results' / 'boundary_decisions_live.json'
MODES = ('mysql', 'oracle', 'sqlserver')


def unique_name():
    return 'kb_bd_' + uuid4().hex[:10]


async def with_manual_sys_int(self, conn):
    """A/B control matching the plugin's old registration order."""
    await conn.set_type_codec('int', encoder=str, decoder=int,
                              schema='sys', format='text')
    await type(self)._init_connection(self, conn)


async def sys_int_ab():
    database, options = settings('sqlserver')
    results = {}
    table = unique_name()
    sync = create_database(database, mode='sqlserver', **options)
    sync.execute_sql(
        'CREATE TABLE %s (id sys.int PRIMARY KEY, flag sys.bit, '
        'amount sys.money, created sys.datetime2, uid sys.uniqueidentifier)' %
        table)
    try:
        for variant in ('driver_native', 'with_manual_int'):
            db = create_database(database, mode='sqlserver', async_=True, **options)
            if variant == 'with_manual_int':
                db._init_connection = MethodType(with_manual_sys_int, db)
            try:
                values = {}
                for typename, (expression, expected_type) in TYPE_CASTS.items():
                    value = (await db.aexecute_sql('SELECT ' + expression)).fetchone()[0]
                    assert isinstance(value, expected_type), (variant, typename, type(value))
                    values[typename] = {'type': type(value).__name__, 'value': str(value)}
                bound = (await db.aexecute_sql('SELECT CAST(%s AS sys.int)',
                                               (42,))).fetchone()[0]
                assert type(bound) is int and bound == 42
                row = (42, True, decimal.Decimal('12.34'),
                       datetime.datetime(2026, 1, 2, 3, 4, 5),
                       UUID('12345678-1234-1234-1234-123456789abc'))
                await db.aexecute_sql(
                    'INSERT INTO %s (id,flag,amount,created,uid) '
                    'VALUES (%%s,%%s,%%s,%%s,%%s)' % table, row)
                stored = sync.execute_sql(
                    'SELECT id,flag,amount,created,uid FROM %s WHERE id=42' %
                    table).fetchone()
                assert stored == row, (variant, stored, row)
                results[variant] = {
                    'types': values, 'bound_int': bound,
                    'stored_types': [type(value).__name__ for value in stored],
                    'stored_values': [str(value) for value in stored]}
                sync.execute_sql('DELETE FROM ' + table)
            finally:
                await db.close_pool()
    finally:
        sync.execute_sql('DROP TABLE IF EXISTS ' + table)
        sync.close()
    assert results['driver_native'] == results['with_manual_int']
    return {'equal': True, 'types_checked': len(TYPE_CASTS),
            'bound_int': results['driver_native']['bound_int'],
            'write_columns_checked': len(results['driver_native']['stored_types'])}


def datetimeoffset_inventory():
    database, options = settings('sqlserver')
    db = create_database(database, mode='sqlserver', **options)
    try:
        rows = db.execute_sql(
            'SELECT t.typname FROM pg_catalog.pg_type t '
            'JOIN pg_catalog.pg_namespace n ON n.oid=t.typnamespace '
            "WHERE n.nspname='sys' AND t.typname IN "
            "('datetimeoffset', 'smalldatetime', 'smallmoney') "
            'ORDER BY t.typname').fetchall()
        names = [row[0] for row in rows]
        return {'available': names, 'datetimeoffset_status':
                'available' if 'datetimeoffset' in names else 'unverified_no_type'}
    finally:
        if not db.is_closed():
            db.close()


def concurrent_safe_ddl(mode, kind):
    database, options = settings(mode)
    table = unique_name()
    setup = create_database(database, mode=mode, **options)
    # Create the common table first. Workers then race to add one constraint
    # or index inside separate explicit transactions.
    def worker(gate):
        db = create_database(database, mode=mode, **options)

        class WorkerItem(db.Model):
            id = IntegerField(primary_key=True)
            value = TextField(unique=(kind == 'unique'),
                              index=(kind == 'index'))

            class Meta:
                table_name = table

        try:
            gate.wait(timeout=10)
            with db.atomic():
                schema = db.schema_class(WorkerItem, database=db)
                if kind == 'unique':
                    schema.ensure_unique_constraints(safe=True)
                else:
                    schema.create_indexes(safe=True)
                assert db.execute_sql('SELECT count(*) FROM ' + table).fetchone()[0] == 0
            return 'pass'
        finally:
            db.close()

    try:
        setup.execute_sql('CREATE TABLE %s (id integer PRIMARY KEY, value varchar(100))' % table)
        gate = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(worker, gate) for _ in range(2)]
            statuses = [future.result(timeout=30) for future in futures]
        indexes = setup.get_indexes(table)
        assert statuses == ['pass', 'pass']
        if kind == 'unique':
            count = setup.execute_sql(
                'SELECT count(*) FROM pg_catalog.pg_constraint c '
                'JOIN pg_catalog.pg_class t ON t.oid=c.conrelid '
                "WHERE t.relname=%s AND c.contype='u'", (table,)).fetchone()[0]
        else:
            count = sum('value' in (index.columns or []) for index in indexes)
        assert count == 1, (mode, kind, count)
        return {'workers': statuses, 'catalog_count': count}
    finally:
        try:
            setup.execute_sql('DROP TABLE IF EXISTS ' + table)
        finally:
            setup.close()


def concurrent_safe_fk(mode):
    database, options = settings(mode)
    parent_name, child_name = unique_name(), unique_name()
    setup = create_database(database, mode=mode, **options)

    def worker(gate):
        db = create_database(database, mode=mode, **options)

        class Parent(db.Model):
            id = IntegerField(primary_key=True)

            class Meta:
                table_name = parent_name

        class Child(db.Model):
            id = IntegerField(primary_key=True)
            parent = ForeignKeyField(Parent, column_name='parent_id')

            class Meta:
                table_name = child_name

        try:
            gate.wait(timeout=10)
            with db.atomic():
                db.schema_class(Child, database=db).create_deferred_foreign_keys(
                    safe=True)
                assert db.execute_sql('SELECT count(*) FROM ' + child_name).fetchone()[0] == 0
            return 'pass'
        finally:
            db.close()

    try:
        setup.execute_sql('CREATE TABLE %s (id integer PRIMARY KEY)' % parent_name)
        setup.execute_sql('CREATE TABLE %s (id integer PRIMARY KEY, '
                          'parent_id integer)' % child_name)
        gate = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(worker, gate) for _ in range(2)]
            statuses = [future.result(timeout=30) for future in futures]
        count = setup.execute_sql(
            'SELECT count(*) FROM pg_catalog.pg_constraint c '
            'JOIN pg_catalog.pg_class t ON t.oid=c.conrelid '
            "WHERE t.relname=%s AND c.contype='f'", (child_name,)).fetchone()[0]
        assert statuses == ['pass', 'pass'] and count == 1, (mode, statuses, count)
        return {'workers': statuses, 'catalog_count': count}
    finally:
        try:
            setup.execute_sql('DROP TABLE IF EXISTS ' + child_name)
            setup.execute_sql('DROP TABLE IF EXISTS ' + parent_name)
        finally:
            setup.close()


def sync_isolation(mode, rounds=5):
    database, options = settings(mode)
    db = create_database(database, mode=mode, pooled=True,
                         max_connections=1, **options)
    observations = []
    try:
        for _ in range(rounds):
            db.connect()
            baseline = str(db.execute_sql('SHOW default_transaction_isolation').fetchone()[0]).lower()
            with db.atomic(isolation_level='SERIALIZABLE'):
                active = str(db.execute_sql('SHOW transaction_isolation').fetchone()[0]).lower()
            after = str(db.execute_sql('SHOW default_transaction_isolation').fetchone()[0]).lower()
            observations.append((baseline, active, after))
            db.close()
        assert all(active == 'serializable' and baseline == after
                   for baseline, active, after in observations), observations
        return {'rounds': rounds, 'observed': observations}
    finally:
        if not db.is_closed():
            db.close()


async def async_isolation(mode, rounds=5):
    database, options = settings(mode)
    db = create_database(database, mode=mode, async_=True,
                         pool_size=1, pool_min_size=1,
                         isolation_level='SERIALIZABLE', **options)
    observations = []
    try:
        for _ in range(rounds):
            default = (await db.aexecute_sql(
                'SHOW default_transaction_isolation')).fetchone()[0]
            raw = db._state.conn.conn
            pid = await raw.fetchval('SELECT pg_backend_pid()')
            async with db.atomic():
                active = (await db.aexecute_sql(
                    'SHOW transaction_isolation')).fetchone()[0]
            observations.append((str(default).lower(), str(active).lower(), pid))
            await db.aclose()
        assert all(default == active == 'serializable'
                   for default, active, _ in observations), observations
        assert len({pid for _, _, pid in observations}) == 1, observations
        return {'rounds': rounds, 'isolation': 'serializable',
                'reused_physical_connection': True}
    finally:
        await db.close_pool()


async def async_transaction_isolation(mode, rounds=5):
    database, options = settings(mode)
    db = create_database(database, mode=mode, async_=True,
                         pool_size=1, pool_min_size=1, **options)
    observed = []
    try:
        baseline = str((await db.aexecute_sql(
            'SHOW default_transaction_isolation')).fetchone()[0]).lower()
        for requested, expected in (('serializable', 'serializable'),
                                    ('repeatable_read', 'repeatable read')):
            for _ in range(rounds):
                async with db.atomic(isolation=requested):
                    active = str((await db.aexecute_sql(
                        'SHOW transaction_isolation')).fetchone()[0]).lower()
                await db.aclose()
                after = str((await db.aexecute_sql(
                    'SHOW default_transaction_isolation')).fetchone()[0]).lower()
                assert active == expected and after == baseline, (
                    mode, requested, active, after, baseline)
                observed.append((requested, active, after))
                await db.aclose()
        return {'rounds_per_level': rounds, 'baseline': baseline,
                'observations': observed}
    finally:
        await db.close_pool()


async def main():
    output = {'sys_int_ab': await sys_int_ab(),
              'datetimeoffset': datetimeoffset_inventory(),
              'concurrent_safe_ddl': {}, 'isolation': {}}
    for mode in MODES:
        output['concurrent_safe_ddl'][mode] = {}
        for kind in ('unique', 'index'):
            output['concurrent_safe_ddl'][mode][kind] = concurrent_safe_ddl(mode, kind)
        output['concurrent_safe_ddl'][mode]['foreign_key'] = concurrent_safe_fk(mode)
        output['isolation'][mode] = {
            'sync': sync_isolation(mode),
            'async': await async_isolation(mode),
            'async_per_transaction': await async_transaction_isolation(mode)}
    RESULT.parent.mkdir(exist_ok=True)
    RESULT.write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    asyncio.run(main())
