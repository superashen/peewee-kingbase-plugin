"""Focused no-server checks for standalone-plugin boundaries.

Run with the clean Peewee source and plugin on PYTHONPATH.  The async tests
also require the plugin's optional greenlet dependency.
"""

import asyncio
import sys
import unittest
from unittest.mock import patch

from peewee import ImproperlyConfigured, OperationalError
from peewee_kingbase import create_database
from peewee_kingbase.playhouse.kingbase_async import translate_placeholders


class PlaceholderTests(unittest.TestCase):
    def test_only_code_placeholders_are_rewritten(self):
        examples = {
            'mysql': "SELECT '%s', `col%s`, value # %s ignored\nFROM t WHERE id=%s",
            'oracle': "SELECT q'[%s]', \"col%s\" FROM t WHERE id=%s -- %s",
            'sqlserver': "SELECT '%s', [column] FROM t WHERE id=%s /* %s */",
        }
        for mode, sql in examples.items():
            with self.subTest(mode=mode):
                out = translate_placeholders(sql, (7,), kes_mode=mode)
                self.assertEqual(out.count('$1'), 1)
                self.assertIn('%s', out)

    def test_operators_and_block_comments(self):
        sql = "SELECT payload #>> '{a}' /* %s */ FROM t WHERE id=%s"
        self.assertEqual(
            translate_placeholders(sql, (1,), kes_mode='mysql'),
            "SELECT payload #>> '{a}' /* %s */ FROM t WHERE id=$1")

    def test_bad_bind_count_and_mixed_styles_are_rejected(self):
        for mode in ('mysql', 'oracle', 'sqlserver'):
            with self.subTest(mode=mode):
                with self.assertRaises(ValueError):
                    translate_placeholders('SELECT %s, %s', (1,), kes_mode=mode)
                with self.assertRaises(ValueError):
                    translate_placeholders('SELECT $1, %s', (1,), kes_mode=mode)

    def test_standard_and_escape_strings_have_distinct_backslash_rules(self):
        for mode in ('mysql', 'oracle', 'sqlserver'):
            with self.subTest(mode=mode):
                self.assertEqual(
                    translate_placeholders(
                        "SELECT 'C:\\' AS path, %s AS bound, 'ok' AS tail",
                        ('value',), kes_mode=mode),
                    "SELECT 'C:\\' AS path, $1 AS bound, 'ok' AS tail")
                self.assertEqual(
                    translate_placeholders("SELECT E'a\\'b', %s", (1,),
                                           kes_mode=mode),
                    "SELECT E'a\\'b', $1")

    def test_sqlserver_bracketed_identifiers_do_not_consume_parameters(self):
        self.assertEqual(
            translate_placeholders(
                'SELECT %s AS [first%s], %s AS [second%%]',
                ('one', 'two'), kes_mode='sqlserver'),
            'SELECT $1 AS [first%s], $2 AS [second%%]')
        with self.assertRaisesRegex(ValueError, 'bracketed identifier'):
            translate_placeholders('SELECT [open%s, %s', (1,),
                                   kes_mode='sqlserver')


class AsyncDependencyAndPoolTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_asynckb_does_not_use_sync_driver(self):
        for mode in ('mysql', 'oracle', 'sqlserver'):
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode, async_=True)
                with patch.dict(sys.modules, {'asynckb': None}):
                    with self.assertRaisesRegex(ImproperlyConfigured, 'asynckb'):
                        await db._create_pool_async()

    async def test_pool_acquire_timeout(self):
        class NeverAvailablePool:
            async def acquire(self):
                await asyncio.sleep(1)

        for mode in ('mysql', 'oracle', 'sqlserver'):
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode, async_=True,
                                     acquire_timeout=0.01)
                db._pool = NeverAvailablePool()
                with self.assertRaisesRegex(OperationalError, 'timed out'):
                    await db._pool_acquire()


if __name__ == '__main__':
    unittest.main(verbosity=2)
