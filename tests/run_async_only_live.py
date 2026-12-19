"""MySQL-mode BlobField check in an environment without ksycopg2."""

import asyncio
import importlib.util
import os
from uuid import uuid4

from peewee import BlobField, IntegerField
from peewee_kingbase import create_database


async def main():
    assert importlib.util.find_spec('ksycopg2') is None
    db = create_database(
        os.getenv('KINGBASE_MYSQL_ADMIN_DB') or os.environ['KINGBASE_DB'],
        mode='mysql', async_=True,
        host=os.getenv('KINGBASE_MYSQL_HOST') or os.environ['KINGBASE_HOST'],
        port=int(os.environ['KINGBASE_MYSQL_PORT']),
        user=os.getenv('KINGBASE_MYSQL_USER') or os.environ['KINGBASE_USER'],
        password=os.getenv('KINGBASE_MYSQL_PASSWORD') or os.environ['KINGBASE_PASSWORD'])
    table = 'kb_async_only_' + uuid4().hex[:9]

    class Document(db.Model):
        id = IntegerField(primary_key=True)
        payload = BlobField()

        class Meta:
            table_name = table

    assert db.get_binary_type() is bytes
    try:
        await db.acreate_tables([Document])
        await Document.acreate(id=1, payload=b'a\x00b\xff')
        actual = (await Document.aget_by_id(1)).payload
        assert actual == b'a\x00b\xff', (type(actual), actual)
        print('async-only install: BlobField bytes with NUL round-trip PASS')
    finally:
        try:
            await db.adrop_tables([Document], safe=True)
        finally:
            await db.close_pool()


if __name__ == '__main__':
    asyncio.run(main())
