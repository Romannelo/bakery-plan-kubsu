"""Смена. Планирование выпечки и контроль списаний в магазинах."""

import argparse
import csv
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from html import escape
from math import ceil
from pathlib import Path
from time import perf_counter

from generate import FACT, PRODUCTS, REQUEST, SLOTS, STORES, TARGET, generate, write_csv

VERSION = '3.0'
REPORT = FACT + ('forecast', 'planned', 'status', 'delta', 'waste_pct', 'alert')
PLAN = REQUEST + ('forecast', 'planned', 'status')


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys = ON')
    db.executescript(Path(__file__).with_name('schema.sql').read_text(encoding='utf-8'))
    with db:
        db.executemany('INSERT OR IGNORE INTO stores VALUES (?,?)', STORES.items())
        db.executemany('INSERT OR IGNORE INTO products VALUES (?,?,?)',
                       [(sku, *attrs) for sku, attrs in PRODUCTS.items()])
    return db


def parse_day(value):
    day = date.fromisoformat(value)
    if value != day.isoformat():
        raise ValueError('Ожидается дата ГГГГ-ММ-ДД')
    return day


def read_rows(path, fields):
    """Проверяем CSV по мере чтения, диагностируем строку и поле ошибки."""
    seen = set()
    with Path(path).open(encoding='utf-8-sig', newline='') as f:
        reader = csv.reader(f, strict=True)
        if next(reader, None) != list(fields):
            raise ValueError(f'{path}: ожидаются поля {",".join(fields)}')
        for row in reader:
            number = reader.line_num
            try:
                if len(row) != len(fields):
                    raise ValueError('Неверное количество полей')
                store, sku, day, slot = row[:4]
                if store not in STORES:
                    raise ValueError(f'Неизвестный магазин (store_id={store!r})')
                if sku not in PRODUCTS:
                    raise ValueError(f'Неизвестное изделие (sku={sku!r})')
                parse_day(day)
                if slot not in SLOTS:
                    raise ValueError('Недопустимая волна')
                key = (store, sku, day, slot)
                if key in seen:
                    raise ValueError('Повтор ключа в файле')
                seen.add(key)
                for field, raw in zip(fields[4:], row[4:]):
                    if not raw.isascii() or not raw.isdigit() or int(raw) > 10**7:
                        raise ValueError(f'{field}: ожидается целое число от 0 до 10 000 000')
                yield number, key, tuple(map(int, row[4:]))
            except ValueError as exc:
                raise ValueError(f'{path}, строка {number}: {exc}') from exc
    if not seen:
        raise ValueError(f'{path}: нет записей')


def check_transfer(db, key, opening, number):
    morning = db.execute(
        "SELECT closing FROM movements WHERE store_id=? AND sku=? AND day=? AND slot='07:00'",
        key[:3]
    ).fetchone()
    if morning is None or morning['closing'] != opening:
        raise ValueError(f'Строка {number}: нет факта 07:00 или расходятся остатки между волнами')


class MovementImporter:
    def __init__(self, db):
        self.db = db

    def load(self, path):
        transfers = []
        count = 0
        with self.db:
            for number, key, values in read_rows(path, FACT):
                opening, baked, sold, waste, closing_qty = values
                if opening + baked != sold + waste + closing_qty:
                    raise ValueError(
                        f'Строка {number}: нарушен баланс движения для {key}. '
                        f'Доступно {opening + baked}, учтено {sold + waste + closing_qty} шт.'
                    )
                try:
                    self.db.execute('INSERT INTO movements VALUES (?,?,?,?,?,?,?,?,?)', key + values)
                except sqlite3.IntegrityError as exc:
                    raise ValueError(f'Строка {number}: запись уже есть либо нарушено ограничение') from exc
                if key[3] == '14:00':
                    transfers.append((key, opening, number))
                count += 1
            # Откладываем сверку до конца файла, чтобы принять строки в любом порядке.
            for transfer in transfers:
                check_transfer(self.db, *transfer)
        return count


def calculate(sales, opening, batch, capacity):
    """Вернуть прогноз, назначенное количество и статус решения."""
    if len(sales) != 4:
        return None, None, 'manual'
    forecast = sum(sales) / 4
    batches = ceil(max(0, forecast - opening) / batch)
    planned = min(batches, capacity // batch) * batch
    return forecast, planned, 'shortage' if planned + opening < forecast else 'ready'


class Planner:
    def __init__(self, db):
        self.db = db

    def run(self, path):
        count = 0
        with self.db:
            # При повторном расчёте нельзя изменять план уже закрытого интервала.
            self.db.execute('BEGIN IMMEDIATE')
            for number, key, values in read_rows(path, REQUEST):
                store, sku, day, slot = key
                opening, capacity = values
                if slot == '14:00':
                    check_transfer(self.db, key, opening, number)
                exists = self.db.execute(
                    'SELECT 1 FROM movements WHERE store_id=? AND sku=? AND day=? AND slot=?',
                    key
                ).fetchone()
                if exists:
                    raise ValueError(f'Строка {number}: факт уже загружен, план закрыт')
                target = parse_day(day)
                try:
                    weeks = [(target - timedelta(weeks=i)).isoformat() for i in range(1, 5)]
                except OverflowError as exc:
                    raise ValueError(f'Строка {number}: дата вне диапазона истории') from exc
                sales = [row['sold'] for row in self.db.execute(
                    'SELECT sold FROM movements WHERE store_id=? AND sku=? '
                    'AND day IN (?,?,?,?) AND slot=?', (store, sku, *weeks, slot)
                )]
                batch = self.db.execute('SELECT batch FROM products WHERE sku=?', (sku,)).fetchone()[0]
                result = calculate(sales, opening, batch, capacity)
                self.db.execute(
                    'INSERT INTO plans VALUES (?,?,?,?,?,?,?,?,?) '
                    'ON CONFLICT(store_id,sku,day,slot) DO UPDATE SET '
                    'opening=excluded.opening, capacity=excluded.capacity, '
                    'forecast=excluded.forecast, planned=excluded.planned, status=excluded.status',
                    key + values + result
                )
                count += 1
        return count

    def export(self, folder):
        rows = self.db.execute('SELECT * FROM plans ORDER BY day,store_id,sku,slot')
        write_csv(folder / 'plan.csv', PLAN, rows)


def percent(part, total):
    return 100 * part / total if total else None


def summarize(rows):
    available = sum(r['opening'] + r['baked'] for r in rows)
    waste = sum(r['waste'] for r in rows)
    zeros = sum(r['closing'] == 0 for r in rows)
    return {
        'count': len(rows), 'available': available, 'waste': waste,
        'waste_pct': percent(waste, available), 'zeros': zeros,
        'zero_pct': percent(zeros, len(rows)), 'alerts': sum(r['alert'] == 1 for r in rows),
    }


def formatted(value, suffix=''):
    if value is None:
        return '—'
    return f'{value:.2f}'.replace('.', ',') + suffix


def render_html(rows, totals):
    statuses = {'manual': 'Вручную', 'ready': 'Готово', 'shortage': 'Дефицит', 'missing': 'Нет плана'}
    shops = {r['store_id'] for r in rows}
    scope = next(iter(shops)) if len(shops) == 1 else f'Магазинов в выборке · {len(shops)}'
    day = parse_day(rows[0]['day']).strftime('%d.%m.%Y')
    table = []
    for r in rows:
        marker = ' class="warn"' if r['alert'] else ''
        item = escape(PRODUCTS[r['sku']][0])
        delta = r['delta']
        change = '—' if delta is None else f'{delta:+d}' if delta else '0'
        plan = r['planned'] if r['planned'] is not None else '—'
        table.append(f"""<tr>
<td>{r['store_id']}</td><td><small>{r['sku']}</small> {item}</td><td>{r['slot']}</td>
<td>{r['opening']}</td><td>{plan}</td><td>{r['baked']}</td><td>{change}</td>
<td>{r['sold']}</td><td>{r['waste']}</td><td>{r['closing']}</td>
<td{marker}>{formatted(r['waste_pct'], ' %')}</td><td>{statuses[r['status']]}</td></tr>""")
    return f"""<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Смена · Выпечка за {day}</title>
<style>{STYLE}</style></head>
<body><main>
<header><strong>Смена</strong><span>{scope}</span></header>
<h1>Выпечка за {day}</h1>
<section aria-label="Сводка за день">
<div>Списания<b>{formatted(totals['waste_pct'], ' %')}</b>
{totals['waste']} из {totals['available']} шт. в интервалах</div>
<div>Выше 8 %<b>{totals['alerts']}</b>из {totals['count']} интервалов</div>
<div>Нулевой остаток<b>{formatted(totals['zero_pct'], ' %')}</b>
{totals['zeros']} из {totals['count']} интервалов</div>
</section>
<p>Доля списаний рассчитана от начальных остатков и выпуска по всем интервалам.
При переносе остаток участвует в расчёте повторно.
Нулевой остаток — повод проверить спрос. Сам по себе он не доказывает потерю продаж.</p>
<h2>План и факт, шт.</h2>
<p>Отклонение равно фактическому выпуску за вычетом плана. Прочерк означает отсутствие оценки.
Цветом отмечены списания выше 8 %.</p>
<form onsubmit="return false" hidden>
<label>Поиск <input type="search" placeholder="Магазин, код или изделие"></label>
<label><input type="checkbox"> Только выше 8 %</label>
<output></output>
</form>
<article tabindex="0" aria-label="Движения по магазинам">
<table><thead><tr>
<th>Маг.</th><th>Изделие</th><th>Волна</th><th>Начало</th>
<th>План</th><th>Выпуск</th><th>Откл.</th><th>Продано</th>
<th>Списано</th><th>Конец</th><th>Списания</th><th>Задание</th>
</tr></thead><tbody>{''.join(table)}</tbody></table>
</article>
</main><script>{FILTER}</script></body></html>"""


STYLE = """
* {box-sizing:border-box}
body {margin:0;background:#f8f6f1;color:#173c37;font:15px/1.5 system-ui,sans-serif}
main {max-width:1260px;padding:24px;margin:auto}
header,form {display:flex;align-items:center;flex-wrap:wrap;gap:15px}
header {justify-content:space-between;border-bottom:1px solid #c8d4cd;padding-bottom:12px}
strong {font-size:21px;letter-spacing:-.03em;border-left:6px solid #d86b36;padding-left:9px}
h1,h2 {line-height:1.15;letter-spacing:-.03em}
h1 {font-size:clamp(28px,4vw,44px)}
h2 {margin-bottom:0}
section {display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px}
section div {background:white;padding:18px 22px;border-radius:12px}
section div:first-child {background:#164940;color:white}
b {display:block;font-size:34px;font-variant-numeric:tabular-nums}
p,output {font-size:14px;color:#49615d;max-width:96ch}
form {margin:18px 0}
[hidden] {display:none!important}
input[type=search] {font:inherit;border:1px solid #bac9c1;border-radius:6px;padding:7px;max-width:100%}
input[type=checkbox] {accent-color:#164940}
article {overflow:auto;max-height:70vh;background:white;border-radius:10px}
table {border-spacing:0;width:100%;font-size:14px;font-variant-numeric:tabular-nums}
td,th {padding:10px 9px;border-bottom:1px solid #e4e9e5;text-align:right;white-space:nowrap}
th {position:sticky;top:0;background:#e2ede7}
:is(th,td):nth-child(-n+2),:is(th,td):last-child {text-align:left}
tbody tr:hover {background:#f7f8f2}
small {color:#58736e}
.warn {background:#ffe5cf;color:#91350b;font-weight:700}
@media print {
  @page {size:landscape;margin:10mm}
  body,section div:first-child {background:white;color:black}
  main {padding:0}
  form {display:none}
  article {overflow:visible;max-height:none}
  th {position:static}
  td,th {font-size:9pt;padding:4px}
  tr {break-inside:avoid}
}
"""

FILTER = """
const form = document.querySelector('form');
const [query, alerts, counter] = form.elements;
const rows = document.querySelectorAll('tbody tr');
function filter() {
  const pattern = query.value.toLowerCase().trim();
  let count = 0;
  for (const row of rows) {
    const label = row.cells[0].textContent + ' ' + row.cells[1].textContent;
    row.hidden = !label.toLowerCase().includes(pattern) || (alerts.checked && !row.querySelector('.warn'));
    if (!row.hidden) count++;
  }
  counter.value = 'Видно строк ' + count + ' из ' + rows.length + '. Сводка за весь день.';
}
form.hidden = false;
form.oninput = filter;
filter();
"""


class Reporter:
    def __init__(self, db):
        self.db = db

    def run(self, day, store_id=None):
        parse_day(day)
        sql = """SELECT m.*, p.forecast, p.planned, COALESCE(p.status, 'missing') AS status,
                        m.baked - p.planned AS delta
                 FROM movements m LEFT JOIN plans p USING(store_id, sku, day, slot)
                 WHERE m.day=?"""
        args = [day]
        if store_id is not None:
            if store_id not in STORES:
                raise ValueError('Неизвестный магазин')
            sql += ' AND m.store_id=?'
            args.append(store_id)
        rows = []
        for record in self.db.execute(sql + ' ORDER BY m.store_id,m.sku,m.slot', args):
            row = dict(record)
            available = row['opening'] + row['baked']
            row['waste_pct'] = percent(row['waste'], available)
            # Сравнение без округления. Например, ровно 8 % не вызывает сигнал.
            row['alert'] = int(row['waste'] * 100 > 8 * available) if available else None
            rows.append(row)
        if not rows:
            raise ValueError('За выбранную дату нет движений')
        return rows

    def export(self, folder, rows):
        def records():
            for row in rows:
                yield [f'{row[k]:.2f}' if k == 'waste_pct' and row[k] is not None
                       else row[k] for k in REPORT]

        totals = summarize(rows)
        write_csv(folder / 'report.csv', REPORT, records())
        (folder / 'report.html').write_text(render_html(rows, totals), encoding='utf-8')
        return totals


def report(db, folder, day, store_id=None):
    reporter = Reporter(db)
    rows = reporter.run(day, store_id)
    totals = reporter.export(folder, rows)
    # Отсутствие строк легко принять за отсутствие списаний.
    expected = len(PRODUCTS) * len(SLOTS) * (1 if store_id else len(STORES))
    if len(rows) < expected:
        print(f'Неполная выборка: {len(rows)} из {expected} интервалов. '
              'Проверьте выгрузки до сравнения с целевым уровнем.')
    print(f"Списания: {totals['waste']} из {totals['available']} шт. "
          f"({formatted(totals['waste_pct'], ' %')}). Выше 8 %: {totals['alerts']} строк.")
    print(f"Нулевой остаток: {totals['zeros']} из {totals['count']} "
          f"({formatted(totals['zero_pct'], ' %')}).")


def demo(db, folder):
    generate(folder)
    loader = MovementImporter(db)
    start = perf_counter()
    n = loader.load(folder / 'movements.csv')
    print(f'История: {n} строк за {perf_counter() - start:.3f} с')
    planner = Planner(db)
    elapsed = 0
    for label in ('07', '14'):
        start = perf_counter()
        count = planner.run(folder / f'requests_{label}.csv')
        planner.export(folder)
        elapsed += perf_counter() - start
        print(f'План {label}:00: {count} строк')
        print(f'Факт {label}:00: {loader.load(folder / f"fact_{label}.csv")} строк')
    start = perf_counter()
    report(db, folder, TARGET.isoformat())
    elapsed += perf_counter() - start
    print(f'Расчёт и выгрузка планов и сводки: {elapsed:.3f} с')


def main():
    parser = argparse.ArgumentParser(description='Смена. Учёт выпечки')
    parser.add_argument('--out', type=Path, default=Path('out'), help='Каталог выгрузок и базы')
    parser.add_argument('--version', action='version', version=VERSION)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('demo', help='Сформировать и проверить учебный набор')
    commands.add_parser('import', help='Загрузить движения').add_argument('file', type=Path)
    commands.add_parser('plan', help='Рассчитать и выгрузить задания').add_argument('file', type=Path)
    view = commands.add_parser('report', help='Сверить план и факт за день')
    view.add_argument('day', metavar='ГГГГ-ММ-ДД')
    view.add_argument('--store', help='Код магазина, например M01')
    args = parser.parse_args()
    folder = args.out
    try:
        # Не перезаписываем существующие данные новым примером.
        if args.command == 'demo' and folder.exists() and any(folder.iterdir()):
            i = 2
            while (folder / f'demo-{i}').exists():
                i += 1
            folder = folder / f'demo-{i}'
        folder.mkdir(parents=True, exist_ok=True)
        with closing(connect(folder / 'bakery.db')) as db:
            if args.command == 'demo':
                demo(db, folder)
            elif args.command == 'import':
                print('Строк загружено:', MovementImporter(db).load(args.file))
            elif args.command == 'plan':
                planner = Planner(db)
                print('Строк рассчитано:', planner.run(args.file))
                planner.export(folder)
                counts = dict(db.execute('SELECT status, COUNT(*) FROM plans GROUP BY status'))
                print('Всего в plan.csv. Ручная проверка:', counts.get('manual', 0),
                      'Дефицит:', counts.get('shortage', 0))
            elif args.command == 'report':
                report(db, folder, args.day, args.store)
        print('Каталог:', folder)
    except (ValueError, OSError, csv.Error, sqlite3.Error) as exc:
        parser.exit(1, f'Ошибка: {exc}\n')


if __name__ == '__main__':
    main()
