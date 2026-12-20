"""Детерминированные учебные данные. Фактических данных магазинов здесь нет."""

import csv
from datetime import date, timedelta
from pathlib import Path

TARGET = date(2026, 12, 14)
SLOTS = ('07:00', '14:00')
STORES = {f'M{i:02}': f'Магазин {i:02}' for i in range(1, 11)}
PRODUCTS = {
    'B01': ('Круассан', 6), 'B02': ('Багет', 4), 'B03': ('Булочка с маком', 6),
    'B04': ('Слойка с яблоком', 8), 'B05': ('Чиабатта', 4), 'B06': ('Ватрушка', 6),
    'B07': ('Рогалик', 8), 'B08': ('Хлеб ржаной', 4), 'B09': ('Плюшка', 6),
    'B10': ('Булочка с корицей', 6), 'B11': ('Слойка с сыром', 8), 'B12': ('Пирожок', 8)
}
KEY = ('store_id', 'sku', 'day', 'slot')
REQUEST = KEY + ('opening', 'capacity')
FACT = KEY + ('opening', 'baked', 'sold', 'waste', 'closing')


def write_csv(path, fields, records):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(fields)
        writer.writerows(records)


def movements(first, days):
    for offset in range(days):
        day = first + timedelta(days=offset)
        n = (day - TARGET).days
        for i, store in enumerate(STORES):
            for j, (sku, (_, batch)) in enumerate(PRODUCTS.items()):
                opening = (i + j + n) % 5
                for wave, slot in enumerate(SLOTS):
                    # Каждой позиции заранее отведено не более четырёх партий.
                    seed = 19 * i + 13 * j + n * 7 + 11 * wave
                    baked = batch * (2 + seed % 3)
                    waste = seed % 4
                    closing = (seed // 4) % 5
                    sold = opening + baked - waste - closing
                    if i == j == wave == 0 and n % 7 == 0:
                        if n == 0:
                            opening, baked, sold, waste, closing = 4, 18, 19, 2, 1
                        else:
                            sold = 26 + 2 * (n // 7)
                            opening, baked = 2, 24
                            waste, closing = 2, 24 - sold
                    yield store, sku, day.isoformat(), slot, opening, baked, sold, waste, closing
                    opening = closing


def generate(folder):
    folder.mkdir(exist_ok=True, parents=True)
    write_csv(folder / 'movements.csv', FACT, movements(TARGET - timedelta(days=28), 28))
    for label, slot in zip(('07', '14'), SLOTS):
        rows = [r for r in movements(TARGET, 1) if r[3] == slot]
        requests = (r[:5] + (4 * PRODUCTS[r[1]][1],) for r in rows)
        write_csv(folder / f'requests_{label}.csv', REQUEST, requests)
        write_csv(folder / f'fact_{label}.csv', FACT, rows)


if __name__ == '__main__':
    generate(Path('out'))
