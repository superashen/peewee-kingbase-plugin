"""Live, disposable-table smoke test against an unmodified Peewee 4.2.6.

Supply KINGBASE_* connection settings in the environment and set
PEEWEE_CLEAN_SOURCE to the pristine source directory.  No secrets are printed.
"""

import asyncio
import os
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import peewee
from peewee import IntegerField, TextField
from playhouse.migrate import migrate

from peewee_kingbase import KingbaseKeyValue, create_database
from peewee_kingbase.playhouse.kingbase_dataset import DataSet, KingbaseDataSet
from peewee_kingbase.playhouse.kingbase_db_url import ModeMismatchError, aconnect, connect
from peewee_kingbase.playhouse.kingbase_migrate import SchemaMigrator, migrator_for
from peewee_kingbase.playhouse.kingbase_reflection import Introspector, generate_models, introspect
from peewee_kingbase.kingbase_pwiz import render_models


def settings(mode):
    prefix = 'KINGBASE_' + mode.upper()
    return (
        os.getenv(prefix + '_ADMIN_DB') or os.environ['KINGBASE_DB'],
        dict(host=os.getenv(prefix + '_HOST') or os.environ['KINGBASE_HOST'],
             port=int(os.environ[prefix + '_PORT']),
             user=os.getenv(prefix + '_USER') or os.environ['KINGBASE_USER'],
             password=(os.getenv(prefix + '_PASSWORD') or
                       os.environ['KINGBASE_PASSWORD'])))


def url_for(database, options):
    return 'kingbase://%s:%s@%s:%s/%s' % (
        quote(options['user'], safe=''),
        quote(options['password'], safe=''),
        options['host'], options['port'], quote(database, safe=''))


def sync_case(mode):
    database, options = settings(mode)
    name = 'kbplg_' + uuid4().hex[:10]
    db = create_database(database, mode=mode, **options)

    class Item(db.Model):
        id = IntegerField(primary_key=True)
        name = TextField()

        class Meta:
            table_name = name

    try:
        db.connect()
        assert db.execute_sql('SHOW database_mode').fetchone()[0] == mode
        db.create_tables([Item])
        Item.create(id=1, name='one')
        assert Item.get_by_id(1).name == 'one'
        migrator = SchemaMigrator.from_database(db)
        assert type(migrator) is type(migrator_for(db))
        migrate(migrator.add_column(name, 'note', TextField(null=True)))
        assert name in introspect(db).model_names
        assert name in Introspector.from_database(db).introspect().model_names
        assert name in generate_models(db)
        assert KingbaseDataSet(db)._migrator is not None
        assert DataSet(db)._migrator is not None
        assert 'from peewee_kingbase.playhouse.dialects import' in render_models(
            db, tables=[name])
        kv = KingbaseKeyValue(database=db,
                              table_name='kbkv_' + uuid4().hex[:10])
        try:
            kv['key'] = 'first'
            kv['key'] = 'second'
            kv.update({'key': 'third', 'other': 'fourth'})
            assert kv['key'] == 'third' and kv['other'] == 'fourth'
        finally:
            kv.model.drop_table(safe=True)
    finally:
        try:
            db.drop_tables([Item], safe=True)
        finally:
            if not db.is_closed():
                db.close()

    url = url_for(database, options)
    dataset = DataSet(url=url + '?mode=' + mode)
    try:
        assert dataset._database.kes_mode == mode
    finally:
        dataset.close()
    inferred = DataSet(url)
    try:
        assert inferred._database.kes_mode == mode
    finally:
        inferred.close()
    for suffix in ('?mode=' + mode, '', '?mode=' + mode + '&pooled=true'):
        pooled = 'pooled=true' in suffix
        udb = connect(url + suffix, **({'max_connections': 2} if pooled else {}))
        try:
            udb.connect()
            assert udb.execute_sql('SELECT 1').fetchone()[0] == 1
        finally:
            if not udb.is_closed():
                udb.close()
    wrong = 'oracle' if mode != 'oracle' else 'mysql'
    try:
        bad = connect(url + '?mode=' + wrong)
        bad.connect()
    except ModeMismatchError:
        pass
    else:
        raise AssertionError('wrong mode was accepted')
    print(mode, 'sync, migration, reflection, dataset, pwiz, URL, pool: PASS')


async def async_case(mode):
    database, options = settings(mode)
    name = 'kbplg_' + uuid4().hex[:10]
    db = create_database(database, mode=mode, async_=True, **options)

    class Item(db.Model):
        id = IntegerField(primary_key=True)
        name = TextField()

        class Meta:
            table_name = name

    try:
        await db.acreate_tables([Item])
        await Item.acreate(id=1, name='one')
        assert (await Item.aget_by_id(1)).name == 'one'
        async with db.atomic():
            async with db.atomic():
                await Item.acreate(id=2, name='two')
        assert (await Item.aget_by_id(2)).name == 'two'
        async with db.atomic():
            await Item.acreate(id=3, name='outer')
            try:
                async with db.atomic():
                    await Item.acreate(id=4, name='rolled-back')
                    raise RuntimeError('test savepoint rollback')
            except RuntimeError:
                pass
        assert await db.count(Item.select().where(Item.id == 3)) == 1
        assert await db.count(Item.select().where(Item.id == 4)) == 0
    finally:
        try:
            await db.adrop_tables([Item], safe=True)
        finally:
            await db.close_pool()

    url_db = await aconnect(url_for(database, options))
    try:
        assert (await url_db.run(lambda: url_db.execute_sql(
            'SELECT 1').fetchone()))[0] == 1
    finally:
        await url_db.close_pool()
    print(mode, 'async model CRUD, nested atomic, async URL: PASS')


async def main():
    clean_source = Path(os.environ['PEEWEE_CLEAN_SOURCE']).resolve()
    assert Path(peewee.__file__).resolve() == clean_source / 'peewee.py', (
        'test must load the unmodified Peewee source')
    for mode in ('mysql', 'oracle', 'sqlserver'):
        sync_case(mode)
        await async_case(mode)


if __name__ == '__main__':
    asyncio.run(main())
