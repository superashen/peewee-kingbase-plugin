"""Async-only live smoke across Python versions and KingbaseES modes."""

import asyncio
import importlib.util
import json
from pathlib import Path
import sys
from uuid import uuid4

from peewee import CharField, IntegerField
from peewee_kingbase import create_database
from smoke_clean_peewee import settings


async def check_mode(mode):
    database, options = settings(mode)
    db = create_database(database, mode=mode, async_=True, **options)
    table = 'kb_cv_' + uuid4().hex[:10]

    class Item(db.Model):
        id = IntegerField(primary_key=True)
        value = CharField()

        class Meta:
            table_name = table

    try:
        await db.acreate_tables([Item])
        await Item.acreate(id=1, value='before')
        async with db.atomic():
            await db.aexecute_sql(
                'UPDATE %s SET value=%%s WHERE id=%%s' % table,
                ('after', 1))
        row = await Item.aget_by_id(1)
        assert row.value == 'after', (mode, row.value)
        return {'status': 'pass', 'mode': mode, 'value': row.value}
    finally:
        try:
            await db.adrop_tables([Item], safe=True)
        finally:
            await db.close_pool()


async def main():
    assert importlib.util.find_spec('ksycopg2') is None, (
        'This test verifies the async-only dependency path')
    results = {}
    for mode in ('mysql', 'oracle', 'sqlserver'):
        results[mode] = await check_mode(mode)
    output = (Path(__file__).resolve().parent / 'results' /
              ('python%d%d_async_latest.json' % sys.version_info[:2]))
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps({
        'python': sys.version.split()[0], 'driver': 'asynckb',
        'sync_driver_installed': False, 'results': results,
    }, ensure_ascii=False, indent=2) + '\n')
    print(output, {mode: item['status'] for mode, item in results.items()})


if __name__ == '__main__':
    asyncio.run(main())
