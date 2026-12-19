"""Targeted live checks for migration, reflection, cancellation and concurrency.

Run with the environment documented in README.md. Every table
has a random name and is removed after its check; credentials are never logged.
"""

import asyncio
import os
from pathlib import Path
from uuid import uuid4

import peewee
from peewee import (BooleanField, CharField, DateTimeField, DecimalField,
                    IntegerField, SQL, TextField, UUIDField)
from playhouse.migrate import migrate

from peewee_kingbase import create_database
from peewee_kingbase.playhouse.kingbase_migrate import migrator_for
from peewee_kingbase.playhouse.kingbase_reflection import generate_models
from peewee_kingbase.playhouse.kingbase_reflection import KingbaseIntrospector
from smoke_clean_peewee import settings


def sqlserver_migration_and_reflection():
    database, options = settings('sqlserver')
    db = create_database(database, mode='sqlserver', **options)
    suffix = uuid4().hex[:10]
    parent = 'kb_bound_p_' + suffix
    child = 'kb_bound_c_' + suffix
    quoted_parent, quoted_child = '"%s"' % parent, '"%s"' % child
    try:
        db.connect()
        db.execute_sql('CREATE TABLE %s ('
                       'id INT PRIMARY KEY, code VARCHAR(20) NOT NULL UNIQUE, '
                       'flag BIT, amount DECIMAL(12,3), happened DATETIME2, '
                       'note VARCHAR(MAX), uid UNIQUEIDENTIFIER)' % quoted_parent)
        db.execute_sql('CREATE TABLE %s ('
                       'id INT PRIMARY KEY, parent_code VARCHAR(20) '
                       'REFERENCES %s(code), payload VARCHAR(20))' %
                       (quoted_child, quoted_parent))
        db.execute_sql('CREATE INDEX "%s_payload_idx" ON %s(payload)' %
                       (child, quoted_child))
        db.execute_sql("INSERT INTO %s (id, code) VALUES (1, 'c1')" %
                       quoted_parent)
        db.execute_sql('INSERT INTO %s (id, parent_code, payload) VALUES '
                       "(1, 'c1', 'before')" % quoted_child)
        migrate(migrator_for(db).alter_column_type(
            child, 'payload', CharField(max_length=80, null=True)))
        columns = {column.name: column for column in db.get_columns(child)}
        assert '80' in columns['payload'].full_type.lower(), columns['payload']
        assert db.execute_sql('SELECT payload FROM %s WHERE id = 1' %
                              quoted_child).fetchone()[0] == 'before'
        db.execute_sql("UPDATE %s SET payload = 'after' WHERE id = 1" %
                       quoted_child)
        assert db.execute_sql('SELECT payload FROM %s WHERE id = 1' %
                              quoted_child).fetchone()[0] == 'after'
        migrate(migrator_for(db).alter_column_type(
            child, 'payload', CharField(max_length=100, null=False)))
        columns = {column.name: column for column in db.get_columns(child)}
        assert '100' in columns['payload'].full_type.lower()
        assert not columns['payload'].null
        migrate(migrator_for(db).alter_add_column(
            child, 'status', CharField(
                max_length=12, null=False,
                constraints=[SQL("DEFAULT 'ready'")])))
        assert db.execute_sql('SELECT status FROM %s WHERE id = 1' %
                              quoted_child).fetchone()[0] == 'ready'
        assert 'status' in {column.name for column in db.get_columns(child)}

        result = KingbaseIntrospector.from_database(db).introspect(
            table_names=[parent, child])
        assert set((parent, child)).issubset(result.model_names)
        fields = result.columns[parent]
        expected = {'flag': BooleanField, 'amount': DecimalField,
                    'happened': DateTimeField, 'note': TextField,
                    'uid': UUIDField}
        for name, field_type in expected.items():
            assert fields[name].field_class is field_type, (
                name, fields[name].field_class)
        assert len(db.get_foreign_keys(child)) == 1
        assert any(index.columns == ['payload'] for index in
                   db.get_indexes(child))
        models = generate_models(db, table_names=[parent, child])
        assert {parent, child}.issubset(models)
        print('sqlserver nullable/non-null type migration, default add, typed '
              'reflection, FK/index: PASS')
    finally:
        if not db.is_closed():
            db.execute_sql('DROP TABLE IF EXISTS %s' % quoted_child)
            db.execute_sql('DROP TABLE IF EXISTS %s' % quoted_parent)
            db.close()


async def async_cancellation_and_concurrency(mode):
    database, options = settings(mode)
    db = create_database(database, mode=mode, async_=True, pool_size=2,
                         pool_min_size=0, acquire_timeout=5, **options)
    name = 'kb_bound_a_' + uuid4().hex[:10]

    class Item(db.Model):
        id = IntegerField(primary_key=True)
        value = TextField()

        class Meta:
            table_name = name

    try:
        await db.acreate_tables([Item])
        entered = asyncio.Event()

        async def canceled_worker():
            async with db.atomic():
                await Item.acreate(id=1, value='cancel-me')
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(canceled_worker())
        await asyncio.wait_for(entered.wait(), 10)
        task.cancel()
        try:
            await asyncio.wait_for(task, 10)
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError('canceled worker did not cancel')
        assert await db.count(Item.select().where(Item.id == 1)) == 0
        await db.aclose()

        both_entered = asyncio.Event()
        release = asyncio.Event()
        entered_count = 0

        async def worker(row_id, should_rollback):
            nonlocal entered_count
            try:
                async with db.atomic():
                    await Item.acreate(id=row_id, value=str(row_id))
                    entered_count += 1
                    if entered_count == 2:
                        both_entered.set()
                    await release.wait()
                    if should_rollback:
                        raise ValueError('intentional rollback')
            except ValueError as exc:
                assert str(exc) == 'intentional rollback'
            finally:
                await db.aclose()

        tasks = [asyncio.create_task(worker(2, False)),
                 asyncio.create_task(worker(3, True))]
        try:
            await asyncio.wait_for(both_entered.wait(), 10)
            waiter = asyncio.create_task(db.aconnect())
            await asyncio.sleep(0.05)
            assert not waiter.done(), 'pool unexpectedly exceeded two slots'
            waiter.cancel()
            try:
                await waiter
            except asyncio.CancelledError:
                pass
            else:
                raise AssertionError('canceled pool waiter did not cancel')
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        finally:
            release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 10)
        assert await db.count(Item.select().where(Item.id == 2)) == 1
        assert await db.count(Item.select().where(Item.id == 3)) == 0
        await db.aclose()

        # A fresh pair must still acquire both pool slots after cancellation.
        assert await asyncio.wait_for(asyncio.gather(
            db.run(lambda: db.execute_sql('SELECT 1').fetchone()[0]),
            db.run(lambda: db.execute_sql('SELECT 1').fetchone()[0])), 10) == [1, 1]
        print(mode, 'async cancellation rollback, task isolation, pool reuse: PASS')
    finally:
        try:
            await db.adrop_tables([Item], safe=True)
        finally:
            await db.close_pool()


async def main():
    expected = Path(os.environ['PEEWEE_CLEAN_SOURCE']).resolve() / 'peewee.py'
    assert Path(peewee.__file__).resolve() == expected
    sqlserver_migration_and_reflection()
    for mode in ('mysql', 'oracle', 'sqlserver'):
        await async_cancellation_and_concurrency(mode)


if __name__ == '__main__':
    asyncio.run(main())
