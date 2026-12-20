import csv
import tempfile
import unittest
from pathlib import Path

from bakery import MovementImporter, Planner, Reporter, calculate, connect, summarize
from generate import FACT, REQUEST, generate, write_csv


class BakeryCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.db = connect(':memory:')
        self.addCleanup(self.db.close)
        self.loader = MovementImporter(self.db)


class ImportTests(BakeryCase):
    def test_history(self):
        generate(self.folder)
        self.assertEqual(self.loader.load(self.folder / 'movements.csv'), 6720)

    def test_atomic_import(self):
        path = self.folder / 'bad.csv'
        valid = ['M01', 'B01', '2026-12-14', '07:00', 4, 18, 19, 2, 1]
        for field, bad in [(0, 'M99'), (1, 'B99'), (2, '2026-02-31'), (3, '12:00'),
                           (4, -1), (5, '0.5'), (6, 18), (7, ''), (8, 2)]:
            row = ['M02', *valid[1:]]
            row[field] = bad
            with self.subTest(field=field):
                write_csv(path, FACT, [valid, row])
                with self.assertRaises(ValueError):
                    self.loader.load(path)
                self.assertEqual(self.db.execute('SELECT count(*) FROM movements').fetchone()[0], 0)

    def test_duplicate_and_transfer(self):
        path = self.folder / 'input.csv'
        key = ['M01', 'B01', '2026-12-14']
        a = key + ['07:00', 4, 18, 19, 2, 1]
        b = key + ['14:00', 1, 12, 12, 1, 0]
        for rows in ([a, a], [b], [a, key + ['14:00', 2, 12, 12, 1, 1]]):
            write_csv(path, FACT, rows)
            with self.assertRaises(ValueError):
                self.loader.load(path)
        write_csv(path, FACT, [b, a])
        self.assertEqual(self.loader.load(path), 2)
        with self.assertRaises(ValueError):
            self.loader.load(path)


class PlanTests(BakeryCase):
    def test_batches(self):
        sales = [18, 20, 22, 24]
        self.assertEqual(calculate(sales, 4, 6, 24), (21, 18, 'ready'))
        self.assertEqual(calculate(sales, 4, 6, 17), (21, 12, 'shortage'))
        self.assertEqual(calculate(sales, 4, 6, 5), (21, 0, 'shortage'))
        self.assertEqual(calculate(sales, 21, 6, 0), (21, 0, 'ready'))
        self.assertEqual(calculate([6, 6, 6, 7], 0, 6, 12), (6.25, 12, 'ready'))
        self.assertEqual(calculate(sales[:3], 4, 6, 24), (None, None, 'manual'))

    def test_waves(self):
        generate(self.folder)
        planner = Planner(self.db)
        self.loader.load(self.folder / 'movements.csv')
        planner.run(self.folder / 'requests_07.csv')
        self.loader.load(self.folder / 'fact_07.csv')
        with self.assertRaisesRegex(ValueError, 'план закрыт'):
            planner.run(self.folder / 'requests_07.csv')
        path = self.folder / 'bad.csv'
        write_csv(path, REQUEST, [('M01', 'B01', '2026-12-14', '14:00', 0, 24)])
        with self.assertRaisesRegex(ValueError, 'остатки'):
            planner.run(path)
        planner.run(self.folder / 'requests_14.csv')
        rows = self.db.execute("SELECT forecast,planned,status FROM plans "
                               "WHERE store_id='M01' AND sku='B01' ORDER BY slot")
        self.assertEqual(list(map(tuple, rows)), [(21, 18, 'ready'), (17.75, 18, 'ready')])

    def test_recalculate_and_rollback(self):
        path = self.folder / 'req.csv'
        row = ('M01', 'B01', '2026-12-14', '07:00', 4, 24)
        planner = Planner(self.db)
        for capacity in (24, 18):
            write_csv(path, REQUEST, [row[:5] + (capacity,)])
            self.assertEqual(planner.run(path), 1)
        write_csv(path, REQUEST, [row, row])
        with self.assertRaisesRegex(ValueError, 'Повтор'):
            planner.run(path)
        rows = self.db.execute('SELECT capacity,forecast,planned,status FROM plans')
        self.assertEqual(list(map(tuple, rows)), [(18, None, None, 'manual')])


class ReportTests(BakeryCase):
    def test_threshold_and_missing_plans(self):
        day = '2026-12-14'
        key = ('M01', 'B01', day, '07:00')
        path = self.folder / 'sample.csv'
        write_csv(path, REQUEST, [key + (1, 24)])
        Planner(self.db).run(path)
        write_csv(path, FACT, [
            key + (1, 24, 23, 2, 0),
            ('M01', 'B02', day, '07:00', 1, 4, 2, 1, 2),
            ('M02', 'B01', day, '07:00', 0, 0, 0, 0, 0),
        ])
        self.loader.load(path)
        reporter = Reporter(self.db)
        rows = reporter.run(day, 'M01')
        self.assertEqual([r['status'] for r in rows], ['manual', 'missing'])
        self.assertEqual([r['delta'] for r in rows], [None, None])
        self.assertEqual([r['alert'] for r in rows], [0, 1])
        self.assertEqual(summarize(rows)['waste_pct'], 10)  # 3 из 30
        self.assertEqual(summarize(rows)['zero_pct'], 50)
        empty = reporter.run(day, 'M02')
        self.assertIsNone(empty[0]['alert'])
        self.assertIsNone(empty[0]['waste_pct'])
        self.assertIsNone(summarize(empty)['waste_pct'])
        with self.assertRaises(ValueError):
            reporter.run(day, 'M03')

    def test_threshold_before_rounding(self):
        path = self.folder / 'precise.csv'
        write_csv(path, FACT, [('M01', 'B01', '2026-12-14', '07:00', 0, 30000, 27599, 2401, 0)])
        self.loader.load(path)
        row = Reporter(self.db).run('2026-12-14')[0]
        self.assertEqual(round(row['waste_pct'], 2), 8)
        self.assertEqual(row['alert'], 1)

    def test_daily_output(self):
        generate(self.folder)
        self.loader.load(self.folder / 'movements.csv')
        for label in ('07', '14'):
            Planner(self.db).run(self.folder / f'requests_{label}.csv')
            self.loader.load(self.folder / f'fact_{label}.csv')
        reporter = Reporter(self.db)
        rows = reporter.run('2026-12-14')
        totals = reporter.export(self.folder, rows)
        self.assertEqual(totals['count'], 240)
        self.assertEqual(totals['alerts'], 111)
        self.assertEqual(totals['zeros'], 48)
        self.assertAlmostEqual(totals['waste_pct'], 36200 / 4947)
        with (self.folder / 'report.csv').open(encoding='utf-8-sig', newline='') as f:
            report = list(csv.DictReader(f))
        self.assertEqual(len(report), 240)
        self.assertEqual(report[0]['waste_pct'], '9.09')
        self.assertEqual(report[0]['delta'], '0')
        self.assertEqual(report[1]['delta'], '6')
        page = (self.folder / 'report.html').read_text(encoding='utf-8')
        self.assertIn('7,32 %', page)
        self.assertIn('Круассан', page)
