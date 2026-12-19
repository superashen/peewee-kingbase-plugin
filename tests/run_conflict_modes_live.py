"""Disposable-table sync/async conflict handling against pristine Peewee."""

import asyncio
import os
from uuid import uuid4

from peewee import AutoField, CharField

from peewee_kingbase import create_database
from smoke_clean_peewee import settings


def model_for(db, name):
    class Item(db.Model):
        id = AutoField()
        code = CharField(max_length=30, unique=True)
        note = CharField(max_length=40, column_name='display_name')

        class Meta:
            table_name = name

    return Item


def check_replace_rejected(Item):
    for query in (
            Item.replace(code='A', note='bad'),
            Item.replace_many([{'code': 'A', 'note': 'bad'}]),
            Item.insert(code='A', note='bad').on_conflict('REPLACE')):
        try:
            query.execute()
        except ValueError as exc:
            assert 'only supported actions' in str(exc), str(exc)
        else:
            raise AssertionError('REPLACE unexpectedly accepted')


def exercise_pg_conflicts(Item):
    check_replace_rejected(Item)
    initial_id = Item.insert(code='A', note='first').execute()
    assert isinstance(initial_id, int) and initial_id > 0, initial_id
    update_id = Item.insert(code='A', note='second').on_conflict(
        conflict_target=[Item.code], preserve=[Item.note]).execute()
    assert update_id == initial_id, (initial_id, update_id)
    assert Item.get(Item.code == 'A').note == 'second'

    ignored = Item.insert(code='A', note='ignored').on_conflict(
        action='ignore', conflict_target=[Item.code]).execute()
    assert ignored in (None, 0), ignored
    assert Item.get(Item.code == 'A').note == 'second'

    rows = list(Item.insert(code='A', note='third').on_conflict(
        conflict_target=[Item.code], preserve=[Item.note]).returning(
        Item.id, Item.note).execute())
    assert len(rows) == 1 and rows[0].id == initial_id, rows
    assert rows[0].note == 'third', rows[0].note

    Item.insert_many([{'code': 'A', 'note': 'fourth'},
                      {'code': 'B', 'note': 'new'}]).on_conflict(
        conflict_target=[Item.code], preserve=[Item.note]).execute()
    Item.insert(code='A', note='ignored-source').on_conflict(
        conflict_target=[Item.code],
        conflict_where=(Item.code == 'A'),
        update={Item.note: 'fifth'}).execute()
    actual = sorted((row.code, row.note) for row in Item.select())
    assert actual == [('A', 'fifth'), ('B', 'new')], actual
    return {'lastid': initial_id, 'rows': actual, 'replace': 'ValueError'}


def sync_case(mode):
    database, options = settings(mode)
    db = create_database(database, mode=mode, **options)
    Item = model_for(db, 'kbconf_' + uuid4().hex[:10])
    try:
        db.connect()
        db.create_tables([Item], safe=False)
        return exercise_pg_conflicts(Item)
    finally:
        try:
            db.drop_tables([Item], safe=True)
        finally:
            db.close()


async def async_case(mode):
    database, options = settings(mode)
    db = create_database(database, mode=mode, async_=True, **options)
    Item = model_for(db, 'kbconf_' + uuid4().hex[:10])
    try:
        await db.acreate_tables([Item], safe=False)
        return await db.run(exercise_pg_conflicts, Item)
    finally:
        try:
            await db.adrop_tables([Item], safe=True)
        finally:
            await db.close_pool()


def mysql_case():
    database, options = settings('mysql')
    db = create_database(database, mode='mysql', **options)
    Item = model_for(db, 'kbconf_' + uuid4().hex[:10])
    try:
        db.connect()
        db.create_tables([Item], safe=False)
        first = Item.replace(code='A', note='first').execute()
        second = Item.replace(code='A', note='second').execute()
        Item.replace_many([{'code': 'A', 'note': 'third'},
                           {'code': 'B', 'note': 'new'}]).execute()
        actual = sorted((row.code, row.note) for row in Item.select())
        assert actual == [('A', 'third'), ('B', 'new')], actual
        assert isinstance(first, int) and isinstance(second, int)
        return {'rows': actual, 'replace': 'supported'}
    finally:
        try:
            db.drop_tables([Item], safe=True)
        finally:
            db.close()


def schema_case(mode):
    _, options = settings(mode)
    db = create_database(os.environ['KINGBASE_DB'], mode=mode, **options)
    schema_name = 'kbconf_s_' + uuid4().hex[:8]
    class Item(db.Model):
        id = AutoField()
        code = CharField(max_length=30, unique=True)
        note = CharField(max_length=40)
        class Meta:
            schema = schema_name
            table_name = 'entry'
    created_schema = created_table = False
    try:
        db.connect()
        db.execute_sql('CREATE SCHEMA "%s"' % schema_name)
        created_schema = True
        db.create_tables([Item], safe=False)
        created_table = True
        pk = Item.insert(code='A', note='before').execute()
        rows = list(Item.insert(code='A', note='after').on_conflict(
            conflict_target=[Item.code], preserve=[Item.note]).returning(
            Item.id, Item.note).execute())
        assert len(rows) == 1 and rows[0].id == pk
        assert rows[0].note == 'after'
        assert Item.get(Item.code == 'A').note == 'after'
        return {'schema': 'pass', 'lastid': pk}
    finally:
        try:
            if created_table:
                db.drop_tables([Item], safe=True)
            if created_schema:
                db.execute_sql('DROP SCHEMA "%s"' % schema_name)
        finally:
            db.close()


async def main():
    for mode in ('oracle', 'sqlserver'):
        print(mode, 'sync', sync_case(mode), flush=True)
        print(mode, 'async', await async_case(mode), flush=True)
        print(mode, 'schema', schema_case(mode), flush=True)
    print('mysql', mysql_case(), flush=True)


if __name__ == '__main__':
    asyncio.run(main())
