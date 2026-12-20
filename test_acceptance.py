"""Приёмочные испытания через командную строку в изолированном каталоге."""
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

APP = Path(__file__).with_name('bakery.py').resolve()


class Acceptance(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def cli(self, *args, expected=0):
        proc = subprocess.run([sys.executable, str(APP), *args], cwd=self.folder,
                              capture_output=True, encoding='utf-8', timeout=60)
        self.assertEqual(proc.returncode, expected, proc.stderr)
        return proc

    def test_bad_balance_and_retry(self):
        src = self.folder / 'sample.csv'
        records = ('store_id,sku,day,slot,opening,baked,sold,waste,closing\n'
                   'M01,B01,2026-12-14,07:00,4,18,19,2,1\n'
                   'M01,B01,2026-12-14,14:00,1,12,12,1,')
        src.write_text(records + '1\n', encoding='utf-8')
        err = self.cli('import', src, expected=1).stderr
        self.assertIn('Строка 3', err)
        self.assertIn('Доступно 13, учтено 14', err)
        with closing(sqlite3.connect(self.folder / 'out' / 'bakery.db')) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM movements').fetchone()[0], 0)
            src.write_text(records + '0\n', encoding='utf-8')
            self.cli('import', src)
            self.assertEqual(db.execute('SELECT count(*) FROM movements').fetchone()[0], 2)

    def test_incomplete_history_is_visible(self):
        src = self.folder / 'requests.csv'
        header = 'store_id,sku,day,slot,opening,capacity\n'
        src.write_text(header + 'M01,B01,2026-12-14,07:00,4,24\n', encoding='utf-8')
        self.assertIn('Ручная проверка: 1', self.cli('plan', src).stdout)
        plan = self.folder / 'out' / 'plan.csv'
        self.assertIn('4,24,,,manual', plan.read_text(encoding='utf-8-sig'))
        src.write_text(header + 'M01,B01,0001-01-01,07:00,4,24\n', encoding='utf-8')
        self.assertIn('вне диапазона истории', self.cli('plan', src, expected=1).stderr)

    def test_summary_and_scope(self):
        full = self.cli('demo').stdout
        self.assertIn('362 из 4947', full)
        self.assertIn('48 из 240', full)
        filtered = self.cli('report', '2026-12-14', '--store', 'M01').stdout
        self.assertIn('38 из 507', filtered)
        self.assertNotIn('Неполная выборка', filtered)
        html = (self.folder / 'out' / 'report.html').read_text(encoding='utf-8')
        self.assertIn('7,50 %', html)
        self.assertNotIn('M02', html)

    def test_partial_report(self):
        src = self.folder / 'sample.csv'
        src.write_text('store_id,sku,day,slot,opening,baked,sold,waste,closing\n'
                       'M01,B01,2026-12-14,07:00,4,18,19,2,1\n', encoding='utf-8')
        self.cli('import', src)
        self.assertIn('1 из 240 интервалов', self.cli('report', '2026-12-14').stdout)
        local = self.cli('report', '2026-12-14', '--store', 'M01').stdout
        self.assertIn('1 из 24 интервалов', local)
        self.assertIn('9,09 %', local)
