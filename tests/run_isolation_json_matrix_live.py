"""Three-mode live checks for per-transaction isolation and custom JSON dumps.

Run against the unmodified Peewee 4.2.6 with local KINGBASE_* test settings.
Only disposable, randomly named tables are created; results contain no secrets.
"""

import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import peewee
from peewee import IntegerField, JSONField

from peewee_kingbase import create_database
from smoke_clean_peewee import settings


RESULT = (Path(__file__).resolve().parent / 'results' /
          'isolation_json_matrix_live_2026-12-16.json')
MODES = ('mysql', 'oracle', 'sqlserver')


async def fetchval(db, sql):
    cursor = await db.aexecute_sql(sql)
    return cursor.fetchone()[0]


async def isolation_case(mode):
    database, options = settings(mode)
    db = create_database(database, mode=mode, async_=True, **options)
    try:
        assert await fetchval(db, 'SHOW database_mode') == mode
        default = await fetchval(db, 'SHOW default_transaction_isolation')
        observed = {'default': default, 'transactions': {}}
        for requested, expected in (('serializable', 'serializable'),
                                    ('repeatable_read', 'repeatable read')):
            async with db.atomic(isolation=requested):
                within = await fetchval(db, 'SHOW transaction_isolation')
            after = await fetchval(db, 'SHOW transaction_isolation')
            assert within == expected, (mode, requested, within)
            assert after == default, (mode, requested, after, default)
            observed['transactions'][requested] = {'within': within,
                                                   'after': after}

        try:
            async with db.atomic(isolation='serializable'):
                rollback_within = await fetchval(db, 'SHOW transaction_isolation')
                raise RuntimeError('intentional rollback probe')
        except RuntimeError as exc:
            assert str(exc) == 'intentional rollback probe'
        else:
            raise AssertionError('rollback probe did not propagate the error')
        rollback_after = await fetchval(db, 'SHOW transaction_isolation')
        assert rollback_within == 'serializable'
        assert rollback_after == default
        observed['rollback'] = {'within': rollback_within,
                                'after': rollback_after}
        await db.aclose()
        observed['after_reborrow'] = await fetchval(
            db, 'SHOW default_transaction_isolation')
        assert observed['after_reborrow'] == default
        return observed
    finally:
        await db.close_pool()


async def custom_json_case(mode):
    database, options = settings(mode)
    db = create_database(database, mode=mode, async_=True, **options)
    calls = []

    def custom_dumps(value):
        calls.append(value)
        return json.dumps({'source': 'custom-dumps', 'payload': value},
                          ensure_ascii=False)

    name = 'kbpr_json_custom_' + uuid4().hex[:8]

    class Item(db.Model):
        id = IntegerField(primary_key=True)
        data = JSONField(dumps=custom_dumps)

        class Meta:
            table_name = name

    payload = {'label': '中文', 'number': 42}
    expected = {'source': 'custom-dumps', 'payload': payload}
    try:
        await db.acreate_tables([Item])
        await Item.acreate(id=1, data=payload)
        actual = (await Item.aget_by_id(1)).data
        assert calls == [payload], (mode, calls)
        assert actual == expected, (mode, actual)
        return {'custom_dumps_calls': len(calls), 'readback': actual}
    finally:
        try:
            await db.adrop_tables([Item], safe=True)
        finally:
            await db.close_pool()


async def main():
    clean_source = Path(os.environ['PEEWEE_CLEAN_SOURCE']).resolve()
    assert Path(peewee.__file__).resolve() == clean_source / 'peewee.py'
    assert peewee.__version__ == '4.2.6'
    result = {'peewee_version': peewee.__version__, 'results': {}}
    for mode in MODES:
        result['results'][mode] = {
            'single_transaction_isolation': await isolation_case(mode),
            'custom_json_dumps': await custom_json_case(mode),
        }
        print('%s: isolation and custom JSON dumps PASS' % mode)
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n',
                      encoding='utf-8')
    print('3 modes x 2 cases: PASS')


if __name__ == '__main__':
    asyncio.run(main())
