"""Live negative URL, dialect, ARITHABORT, and in-flight cancel checks.

Requires the same protected KINGBASE_* environment as smoke_clean_peewee.py.
Only randomly named tables are created. Passwords are never printed.
"""

import asyncio
import os
from pathlib import Path
from unittest import mock
from uuid import uuid4

import peewee
from peewee import AutoField, Cast, CharField, ForeignKeyField, TextField

from peewee_kingbase import create_database
from peewee_kingbase.playhouse.kingbase_db_url import ModeDetectionError, aconnect, connect
from peewee_kingbase.playhouse.kingbase_reflection import introspect
from smoke_clean_peewee import settings, url_for


def must_fail(call, expected=None):
    try:
        call()
    except Exception as exc:
        if expected is not None:
            assert isinstance(exc, expected), type(exc).__name__
        return type(exc).__name__
    raise AssertionError('invalid connection unexpectedly succeeded')


async def must_fail_async(call, expected=None):
    try:
        await call()
    except Exception as exc:
        if expected is not None:
            assert isinstance(exc, expected), type(exc).__name__
        return type(exc).__name__
    raise AssertionError('invalid async connection unexpectedly succeeded')


def sync_url_negative(mode):
    database, options = settings(mode)
    bad = dict(options, password=options['password'] + '_invalid')
    missing_db = 'kb_missing_' + uuid4().hex[:12]
    for label, url in (('password', url_for(database, bad)),
                       ('database', url_for(missing_db, options))):
        for explicit in (False, True):
            suffix = '?mode=' + mode if explicit else ''
            if explicit:
                def attempt():
                    db = connect(url + suffix)
                    try:
                        db.connect()
                    finally:
                        if not db.is_closed():
                            db.close()
                must_fail(attempt)
            else:
                must_fail(lambda: connect(url), ModeDetectionError)
    unreachable = dict(options, port=1)
    must_fail(lambda: connect(url_for(database, unreachable)),
              ModeDetectionError)
    # A malformed probe result is rejected instead of selecting a dialect.
    with mock.patch('peewee_kingbase.playhouse.kingbase_db_url._detected',
                    side_effect=ModeDetectionError('unknown mode')):
        must_fail(lambda: connect(url_for(database, options)),
                  ModeDetectionError)
    print(mode, 'sync URL password/database/unreachable/unknown mode: PASS')


async def async_url_negative(mode):
    database, options = settings(mode)
    bad = dict(options, password=options['password'] + '_invalid')
    missing_db = 'kb_missing_' + uuid4().hex[:12]
    for label, url in (('password', url_for(database, bad)),
                       ('database', url_for(missing_db, options))):
        for explicit in (False, True):
            suffix = '?mode=' + mode if explicit else ''
            if explicit:
                async def attempt():
                    db = await aconnect(url + suffix)
                    try:
                        await db.run(lambda: db.execute_sql(
                            'SELECT 1').fetchone())
                    finally:
                        await db.close_pool()
                await must_fail_async(attempt)
            else:
                await must_fail_async(lambda: aconnect(url),
                                      ModeDetectionError)
    unreachable = dict(options, port=1)
    await must_fail_async(lambda: aconnect(url_for(database, unreachable)),
                          ModeDetectionError)
    with mock.patch('peewee_kingbase.playhouse.kingbase_db_url._detected',
                    side_effect=ModeDetectionError('unknown mode')):
        await must_fail_async(lambda: aconnect(url_for(database, options)),
                              ModeDetectionError)
    print(mode, 'async URL password/database/unreachable/unknown mode: PASS')


def dialect_case(mode):
    database, options = settings(mode)
    db = create_database(database, mode=mode, **options)
    suffix = uuid4().hex[:10]

    class Parent(db.Model):
        id = AutoField()
        name = CharField(unique=True)
        value = TextField()

        class Meta:
            table_name = 'kb_dialect_p_' + suffix

    class Child(db.Model):
        id = AutoField()
        parent = ForeignKeyField(Parent, null=True)
        note = CharField()

        class Meta:
            table_name = 'kb_dialect_c_' + suffix

    try:
        db.connect()
        db.create_tables([Parent, Child])
        for name in ('alpha', 'bravo', 'charlie', 'delta'):
            row = Parent.create(name=name, value=name)
            assert isinstance(row.id, int)
        names = [row.name for row in (Parent.select()
                 .order_by(Parent.name).limit(2).offset(1))]
        assert names == ['bravo', 'charlie'], (mode, names)
        Child.create(parent=Parent.get(Parent.name == 'alpha'), note='linked')
        Child.create(parent=None, note='empty')
        joined = (Child.select(Child, Parent).join(Parent)
                  .where(Parent.name == 'alpha'))
        assert [row.note for row in joined] == ['linked']
        assert Parent._meta.table_name in introspect(db).model_names
        if mode == 'mysql':
            long_text = 'x' * 301
            Parent.update(value=long_text).where(Parent.name == 'alpha').execute()
            result = (Parent.select(Cast(Parent.value, 'CHAR'))
                      .where(Parent.name == 'alpha').scalar())
            assert result == long_text
        elif mode == 'oracle':
            # Nullable FK must not turn the INNER JOIN into an outer match.
            assert Child.select().join(Parent).count() == 1
        else:
            assert Parent.select().where(Parent.name.ilike('ALPHA')).count() == 1
            assert (Parent.select(Parent.name + '-suffix')
                    .where(Parent.name == 'alpha').scalar()) == 'alpha-suffix'
        print(mode, 'dialect identity/CRUD/page/JOIN and special SQL: PASS')
    finally:
        if not db.is_closed():
            db.drop_tables([Child, Parent], safe=True)
            db.close()


def sqlserver_arithabort_sync():
    database, options = settings('sqlserver')
    db = create_database(database, mode='sqlserver', **options)
    pool = create_database(database, mode='sqlserver', pooled=True,
                           max_connections=1, **options)
    table = 'kb_arith_' + uuid4().hex[:10]
    index = 'kb_arith_idx_' + uuid4().hex[:8]
    try:
        db.connect()
        assert str(db.execute_sql('SHOW arithabort').fetchone()[0]).lower() == 'on'
        db.execute_sql('CREATE TABLE "%s" (id INT PRIMARY KEY, name VARCHAR(40))' % table)
        db.execute_sql('INSERT INTO "%s" (id, name) VALUES (1, \'Alpha\')' % table)
        pool.connect()
        first = pool.connection()
        assert str(pool.execute_sql('SHOW arithabort').fetchone()[0]).lower() == 'on'
        pool.close()
        pool.connect()
        assert pool.connection() is first
        assert str(pool.execute_sql('SHOW arithabort').fetchone()[0]).lower() == 'on'
        pool.close()

        db.execute_sql('SET arithabort OFF')
        assert str(db.execute_sql('SHOW arithabort').fetchone()[0]).lower() == 'off'
        off_failure = must_fail(lambda: db.execute_sql(
            'CREATE INDEX "%s" ON "%s" (LOWER(name))' % (index, table)))
        db.execute_sql('SET arithabort ON')
        db.execute_sql('CREATE INDEX "%s" ON "%s" (LOWER(name))' %
                       (index, table))
        assert db.execute_sql('SELECT name FROM "%s" WHERE id = 1' %
                              table).fetchone()[0] == 'Alpha'
        print('sqlserver ARITHABORT new/reused sync + expression DDL OFF %s/ON pass: PASS' % off_failure)
    finally:
        pool.close_all()
        if not db.is_closed():
            db.execute_sql('DROP TABLE IF EXISTS "%s"' % table)
            db.close()


async def sqlserver_arithabort_async():
    database, options = settings('sqlserver')
    db = create_database(database, mode='sqlserver', async_=True,
                         pool_size=1, **options)
    try:
        def session_state():
            return (db.execute_sql('SHOW arithabort').fetchone()[0],
                    db.execute_sql('SELECT pg_backend_pid()').fetchone()[0])
        first_state, first_pid = await db.run(session_state)
        assert str(first_state).lower() == 'on'
        await db.aclose()
        second_state, second_pid = await db.run(session_state)
        assert str(second_state).lower() == 'on'
        assert second_pid == first_pid, (first_pid, second_pid)
        await db.aclose()
        print('sqlserver ARITHABORT async pool borrow/reborrow: PASS')
    finally:
        await db.close_pool()


async def inflight_cancel(mode):
    database, options = settings(mode)
    sync = create_database(database, mode=mode, **options)
    async_db = create_database(database, mode=mode, async_=True,
                               pool_size=1, acquire_timeout=5, **options)
    table = 'kb_cancel_' + uuid4().hex[:10]
    try:
        sync.connect()
        sync.execute_sql('CREATE TABLE "%s" (id INT PRIMARY KEY)' % table)
        started = asyncio.Event()

        async def worker():
            async with async_db.atomic():
                await async_db.run(lambda: async_db.execute_sql(
                    'INSERT INTO "%s" (id) VALUES (1)' % table))
                started.set()
                await async_db.run(lambda: async_db.execute_sql(
                    'SELECT pg_sleep(5)').fetchone())

        task = asyncio.create_task(worker())
        await asyncio.wait_for(started.wait(), 8)
        await asyncio.sleep(0.3)
        assert not task.done(), 'sleep query did not remain in flight'
        task.cancel()
        try:
            await asyncio.wait_for(task, 8)
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError('in-flight query cancellation did not propagate')
        count = await asyncio.wait_for(async_db.run(lambda:
            async_db.execute_sql('SELECT COUNT(*) FROM "%s"' % table)
            .fetchone()[0]), 8)
        assert count == 0, (mode, count)
        print(mode, 'in-flight SQL cancellation, rollback and pool reuse: PASS')
    finally:
        try:
            await asyncio.wait_for(async_db.close_pool(), 8)
        finally:
            if not sync.is_closed():
                sync.execute_sql('DROP TABLE IF EXISTS "%s"' % table)
                sync.close()


async def main():
    expected = Path(os.environ['PEEWEE_CLEAN_SOURCE']).resolve() / 'peewee.py'
    assert Path(peewee.__file__).resolve() == expected
    for mode in ('mysql', 'oracle', 'sqlserver'):
        sync_url_negative(mode)
        await async_url_negative(mode)
        dialect_case(mode)
    sqlserver_arithabort_sync()
    await sqlserver_arithabort_async()
    for mode in ('mysql', 'oracle', 'sqlserver'):
        await inflight_cancel(mode)


if __name__ == '__main__':
    asyncio.run(main())
