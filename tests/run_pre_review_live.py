"""Targeted three-mode live observations for the pre-review baseline.

Use the local, uncommitted KINGBASE_* environment and a clean Peewee 4.2.6
on PYTHONPATH.  Only randomly named tables are written; all are cleaned up.
Results contain no credentials and are written under tests/results/.
"""

import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import peewee
from peewee import AutoField, DatabaseError, IntegerField, JOIN, JSONField, TextField

from peewee_kingbase import create_database
from smoke_clean_peewee import settings


RESULT = Path(__file__).resolve().parent / 'results' / 'pre_review_live.json'


def table(prefix):
    return 'kbpr_' + prefix + '_' + uuid4().hex[:8]


def error(exc):
    message = str(exc).splitlines()[0][:160]
    for key, value in os.environ.items():
        if ('PASSWORD' in key or 'TOKEN' in key) and value:
            message = message.replace(value, '<redacted>')
    return {'exception': type(exc).__name__, 'message': message}


def configured(mode):
    # Keep the same per-mode target as the established public-entry smoke.
    return settings(mode)


def sync_connection(mode):
    database, options = configured(mode)
    db = create_database(database, mode=mode, **options)
    try:
        db.connect()
        found = db.execute_sql('SHOW database_mode').fetchone()[0]
        return {'observed_mode': str(found), 'expected_mode': mode,
                'select_one': db.execute_sql('SELECT 1').fetchone()[0]}
    finally:
        if not db.is_closed():
            db.close()


def pool_transaction_boundary(mode):
    database, options = configured(mode)
    db = create_database(database, mode=mode, pooled=True,
                         max_connections=1, **options)
    name = table('txn')
    quoted = ('`%s`' if mode == 'mysql' else '"%s"') % name
    try:
        db.connect()
        db.execute_sql('CREATE TABLE %s (id INTEGER PRIMARY KEY, '
                       'status VARCHAR(20))' % quoted)
        db.execute_sql('INSERT INTO %s (id, status) VALUES (1, %s)' %
                       (quoted, '%s'), ('pending',))
        db.execute_sql('BEGIN TRANSACTION' if mode == 'sqlserver' else 'BEGIN')
        db.execute_sql('UPDATE %s SET status = %s WHERE id = 1' %
                       (quoted, '%s'), ('paid',))
        db.close()  # return the same physical connection without commit
        db.connect()
        observed = db.execute_sql('SELECT status FROM %s WHERE id = 1' %
                                  quoted).fetchone()[0]
        db.execute_sql('ROLLBACK')
        after = db.execute_sql('SELECT status FROM %s WHERE id = 1' %
                               quoted).fetchone()[0]
        return {'next_borrow_seen': observed, 'after_rollback': after,
                'expected_next_borrow': 'pending'}
    finally:
        try:
            if db.is_closed():
                db.connect()
            try:
                db.execute_sql('ROLLBACK')
            except Exception:
                pass
            db.execute_sql('DROP TABLE IF EXISTS %s' % quoted)
        finally:
            if not db.is_closed():
                db.close()
            db.close_all()


def sqlserver_bulk_identity():
    database, options = configured('sqlserver')
    db = create_database(database, mode='sqlserver', **options)
    name = table('identity')

    class Customer(db.Model):
        id = AutoField()
        name = TextField()

        class Meta:
            table_name = name

    try:
        db.connect()
        db.create_tables([Customer])
        Customer.insert(id=101, name='single').execute()
        single = [row.id for row in Customer.select().where(Customer.id == 101)]
        try:
            Customer.insert_many([{'id': 102, 'name': 'second'},
                                  {'id': 103, 'name': 'third'}]).execute()
            bulk = {'ids': sorted(row.id for row in Customer.select())}
        except Exception as exc:
            bulk = error(exc)
        extended = {}
        try:
            Customer.insert_many([(104, 'fourth')],
                                 fields=[Customer.id, Customer.name]).execute()
            Customer.insert_from(
                Customer.select((Customer.id + 1), Customer.name).where(
                    Customer.id == 104),
                [Customer.id, Customer.name]).execute()
            extended['explicit_ids'] = sorted(
                row.id for row in Customer.select().where(Customer.id >= 104))
            try:
                Customer.insert(id=104, name='duplicate').execute()
            except DatabaseError:
                extended['duplicate_rejected'] = True
            else:
                extended['duplicate_rejected'] = False
            generated = Customer.create(name='automatic').id
            extended['automatic_id'] = generated
            extended['automatic_readback'] = Customer.get_by_id(generated).name
        except Exception as exc:
            extended = error(exc)
        return {'single_ids': single, 'bulk': bulk,
                'expected_ids': [101, 102, 103], 'extended': extended}
    finally:
        try:
            db.drop_tables([Customer], safe=True)
        finally:
            if not db.is_closed():
                db.close()


def conflict_renamed_field(mode):
    database, options = configured(mode)
    db = create_database(database, mode=mode, **options)
    name = table('conflict')

    class Product(db.Model):
        id = AutoField()
        code = TextField(unique=True)
        title = TextField(column_name='display_name')

        class Meta:
            table_name = name

    try:
        db.connect()
        db.create_tables([Product])
        Product.create(code='A', title='old')
        try:
            Product.insert_many([
                {'code': 'A', 'title': 'Thermos'},
                {'code': 'B', 'title': 'Teapot'},
            ]).on_conflict(conflict_target=[Product.code],
                           preserve=[Product.title]).execute()
            write = 'accepted'
        except Exception as exc:
            write = error(exc)
        rows = sorted((row.code, row.title) for row in Product.select())
        return {'write': write, 'rows': rows,
                'expected_rows': [['A', 'Thermos'], ['B', 'Teapot']]}
    finally:
        try:
            db.drop_tables([Product], safe=True)
        finally:
            if not db.is_closed():
                db.close()


def temporary_batch_create(mode):
    _, options = configured(mode)
    # Template databases forbid temporary objects on these instances.
    database = os.environ.get('KINGBASE_DB', 'test')
    db = create_database(database, mode=mode, **options)
    name = table('temp')

    class SessionRow(db.Model):
        id = IntegerField(primary_key=True)
        value = TextField()

        class Meta:
            table_name = name
            temporary = True

    try:
        db.connect()
        db.create_tables([SessionRow])
        SessionRow.create(id=1, value='session-only')
        same_session = SessionRow.get_by_id(1).value
        db.close()
        db.connect()
        try:
            after_reconnect = SessionRow.get_by_id(1).value
        except DatabaseError:
            after_reconnect = 'not visible'
        return {'same_session': same_session,
                'after_reconnect': after_reconnect,
                'expected_after_reconnect': 'not visible'}
    finally:
        try:
            if db.is_closed():
                db.connect()
            db.execute_sql('DROP TABLE IF EXISTS %s' %
                           (('`%s`' if mode == 'mysql' else '"%s"') % name))
        finally:
            if not db.is_closed():
                db.close()


def temporary_pool_reuse(mode):
    _, options = configured(mode)
    db = create_database(os.environ.get('KINGBASE_DB', 'test'), mode=mode,
                         pooled=True, max_connections=1, **options)
    name = table('pooltemp')

    class SessionRow(db.Model):
        id = IntegerField(primary_key=True)

        class Meta:
            table_name = name
            temporary = True

    try:
        db.connect()
        db.create_tables([SessionRow])
        SessionRow.create(id=7)
        db.close()
        db.connect()
        # Temporary tables belong to a physical session. Pool reuse returns
        # the same session, unlike the fresh connection checked above.
        visible_on_reuse = SessionRow.get_by_id(7).id == 7
        db.drop_tables([SessionRow])
        return {'visible_on_same_session_reuse': visible_on_reuse,
                'explicit_cleanup': 'done'}
    finally:
        try:
            if not db.is_closed():
                db.execute_sql('DROP TABLE IF EXISTS %s' %
                               (('`%s`' if mode == 'mysql' else '"%s"') % name))
                db.close()
        finally:
            db.close_all()


def schema_target(mode):
    _, options = configured(mode)
    db = create_database(os.environ.get('KINGBASE_DB', 'test'),
                         mode=mode, **options)
    namespace = table('schema')
    name = table('same')
    quote = '`' if mode == 'mysql' else '"'

    class Shadow(db.Model):
        id = AutoField()
        code = TextField()
        title = TextField()

        class Meta:
            table_name = name

    class Target(db.Model):
        id = AutoField()
        code = TextField(unique=True)
        title = TextField()

        class Meta:
            table_name = name
            schema = namespace

    created_schema = False
    try:
        db.connect()
        db.execute_sql('CREATE SCHEMA %s%s%s' % (quote, namespace, quote))
        created_schema = True
        db.create_tables([Shadow])
        db.create_tables([Target])
        Shadow.create(id=1, code='A', title='shadow')
        Target.create(id=1, code='A', title='target')
        if mode == 'mysql':
            # The deferred UNIQUE DDL must attach to the target schema.
            from peewee import IntegrityError
            try:
                Target.create(id=2, code='A', title='duplicate')
            except IntegrityError:
                duplicate_rejected = True
            else:
                duplicate_rejected = False
            Target.update(title='updated').where(Target.id == 1).execute()
        else:
            Target.insert(id=1, code='A', title='updated').on_conflict(
                conflict_target=[Target.id], preserve=[Target.title]).execute()
            duplicate_rejected = None
        return {'shadow': Shadow.get_by_id(1).title,
                'target': Target.get_by_id(1).title,
                'target_duplicate_rejected': duplicate_rejected,
                'expected_shadow': 'shadow',
                'expected_target': 'updated'}
    finally:
        try:
            if not db.is_closed():
                db.drop_tables([Target], safe=True)
                db.drop_tables([Shadow], safe=True)
                if created_schema:
                    db.execute_sql('DROP SCHEMA %s%s%s' %
                                   (quote, namespace, quote))
        finally:
            if not db.is_closed():
                db.close()


async def async_json_roundtrip(mode):
    database, options = configured(mode)
    db = create_database(database, mode=mode, async_=True, **options)
    name = table('json')

    class Document(db.Model):
        id = IntegerField(primary_key=True)
        data = JSONField()

        class Meta:
            table_name = name

    try:
        await db.acreate_tables([Document])
        await Document.acreate(id=1, data={'city': 'Shanghai', 'count': 2})
        row = await Document.aget_by_id(1)
        return {'data': row.data,
                'expected_data': {'city': 'Shanghai', 'count': 2}}
    finally:
        try:
            await db.adrop_tables([Document], safe=True)
        finally:
            await db.close_pool()


def pool_mode_mismatch_releases_slot(mode):
    wrong = {'mysql': 'oracle', 'oracle': 'sqlserver',
             'sqlserver': 'mysql'}[mode]
    database, options = configured(wrong)
    db = create_database(database, mode=mode, pooled=True,
                         max_connections=1, **options)
    try:
        try:
            db.connect()
        except Exception as exc:
            return {'exception': type(exc).__name__,
                    'pool_slots_in_use': len(db._in_use),
                    'expected_pool_slots_in_use': 0}
        return {'error': 'wrong mode was accepted'}
    finally:
        if not db.is_closed():
            db.close()
        db.close_all()


async def oracle_nullable_join():
    database, options = configured('oracle')
    db = create_database(database, mode='oracle', async_=True, **options)
    customer_name, order_name = table('cust'), table('orders')

    class Customer(db.Model):
        id = IntegerField(primary_key=True)
        code = TextField(null=True)

        class Meta:
            table_name = customer_name

    class Order(db.Model):
        id = IntegerField(primary_key=True)
        code = TextField(null=True)

        class Meta:
            table_name = order_name

    try:
        await db.acreate_tables([Customer, Order])
        for id_, code in ((1, 'C001'), (2, None)):
            await Customer.acreate(id=id_, code=code)
        for id_, code in ((101, 'C001'), (102, None), (103, 'C003')):
            await Order.acreate(id=id_, code=code)
        query = Order.select(Order.id).join(
            Customer, on=(Order.code == Customer.code)).order_by(Order.id)
        normal = [row.id for row in await db.list(query)]
        streamed = [row.id async for row in db.iterate(query)]
        left_query = Order.select(Order.id).join(
            Customer, JOIN.LEFT_OUTER,
            on=(Order.code == Customer.code)).order_by(Order.id)
        left_normal = [row.id for row in await db.list(left_query)]
        left_streamed = [row.id async for row in db.iterate(left_query)]
        return {'normal': normal, 'streamed': streamed, 'expected': [101],
                'left_normal': left_normal, 'left_streamed': left_streamed,
                'left_expected': [101, 102, 103]}
    finally:
        try:
            await db.adrop_tables([Order, Customer], safe=True)
        finally:
            await db.close_pool()


async def main():
    expected = Path(os.environ['PEEWEE_CLEAN_SOURCE']).resolve() / 'peewee.py'
    assert peewee.__version__ == '4.2.6'
    assert Path(peewee.__file__).resolve() == expected
    output = {'peewee_version': peewee.__version__,
              'peewee_source': str(expected), 'plugin_entry': 'create_database',
              'results': {}}

    def record(name, fn):
        try:
            output['results'][name] = fn()
        except Exception as exc:
            output['results'][name] = error(exc)

    for mode in ('mysql', 'oracle', 'sqlserver'):
        record(mode + '.connection', lambda m=mode: sync_connection(m))
        record(mode + '.pool_transaction',
               lambda m=mode: pool_transaction_boundary(m))
        record(mode + '.pool_mode_mismatch',
               lambda m=mode: pool_mode_mismatch_releases_slot(m))
        record(mode + '.temporary_batch_create',
               lambda m=mode: temporary_batch_create(m))
        record(mode + '.temporary_pool_reuse',
               lambda m=mode: temporary_pool_reuse(m))
    record('sqlserver.bulk_identity', sqlserver_bulk_identity)
    for mode in ('mysql', 'oracle', 'sqlserver'):
        record(mode + '.schema_target', lambda m=mode: schema_target(m))
    for mode in ('oracle', 'sqlserver'):
        record(mode + '.conflict_renamed_field',
               lambda m=mode: conflict_renamed_field(m))
    for mode in ('mysql', 'oracle', 'sqlserver'):
        try:
            output['results'][mode + '.async_json'] = await async_json_roundtrip(mode)
        except Exception as exc:
            output['results'][mode + '.async_json'] = error(exc)
    try:
        output['results']['oracle.nullable_join'] = await oracle_nullable_join()
    except Exception as exc:
        output['results']['oracle.nullable_join'] = error(exc)
    results = output['results']
    checks = {}
    for mode in ('mysql', 'oracle', 'sqlserver'):
        checks[mode + '.pool_transaction'] = (
            results[mode + '.pool_transaction'].get('next_borrow_seen') ==
            'pending')
        checks[mode + '.pool_mode_mismatch'] = (
            results[mode + '.pool_mode_mismatch'].get('exception') ==
            'ModeMismatchError' and
            results[mode + '.pool_mode_mismatch'].get('pool_slots_in_use') == 0)
        checks[mode + '.temporary_batch_create'] = (
            results[mode + '.temporary_batch_create'].get('same_session') ==
            'session-only' and
            results[mode + '.temporary_batch_create'].get('after_reconnect') ==
            'not visible')
        checks[mode + '.temporary_pool_reuse'] = (
            results[mode + '.temporary_pool_reuse'].get(
                'visible_on_same_session_reuse') is True)
        checks[mode + '.async_json'] = (
            results[mode + '.async_json'].get('data') ==
            {'city': 'Shanghai', 'count': 2})
    checks['sqlserver.bulk_identity'] = (
        results['sqlserver.bulk_identity'].get('bulk', {}).get('ids') ==
        [101, 102, 103])
    for mode in ('mysql', 'oracle', 'sqlserver'):
        checks[mode + '.schema_target'] = (
            results[mode + '.schema_target'].get('shadow') == 'shadow' and
            results[mode + '.schema_target'].get('target') == 'updated' and
            (mode != 'mysql' or results[mode + '.schema_target'].get(
                'target_duplicate_rejected') is True))
    for mode in ('oracle', 'sqlserver'):
        checks[mode + '.conflict_renamed_field'] = (
            results[mode + '.conflict_renamed_field'].get('rows') ==
            [('A', 'Thermos'), ('B', 'Teapot')])
    output['checks'] = checks
    RESULT.parent.mkdir(exist_ok=True)
    RESULT.write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n',
                      encoding='utf8')
    print(json.dumps(output['results'], ensure_ascii=False, indent=2))
    if not all(checks.values()):
        raise AssertionError('pre-review live checks failed: %s' %
                             [key for key, passed in checks.items() if not passed])


if __name__ == '__main__':
    asyncio.run(main())
