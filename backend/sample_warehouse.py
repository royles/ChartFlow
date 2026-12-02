"""A small retail warehouse in DuckDB, generated on first use.

It lets the app be tried, and tested, without a Cloudera Data Warehouse. The data
is made up, repeatable (fixed seed) and has the shapes the chart chooser cares
about: sales over time with seasonality, categories, regions, channels.
"""

import csv
import datetime as dt
import math
import random
import tempfile
import threading
from pathlib import Path

import duckdb

from backend.settings import data_dir

SAMPLE_DESCRIPTIONS = {
    "orders": "One row per order line: when it was placed, where, what was sold, and the revenue and cost.",
    "products": "Product catalogue with category, subcategory, unit cost and list price.",
    "stores": "Stores with their region and country.",
    "customers": "Customers with their segment and city.",
}

_lock = threading.Lock()
_REGIONS = {"North": ["Leeds", "Glasgow"], "South": ["Bristol", "Brighton"], "East": ["Norwich", "Cambridge"], "West": ["Cardiff", "Swansea"], "London": ["London"]}
_CATEGORIES = {
    "Electronics": [("Headphones", 40, 90), ("Speakers", 55, 130), ("Chargers", 6, 18), ("Cameras", 120, 320)],
    "Home": [("Lamps", 14, 39), ("Cushions", 5, 16), ("Kettles", 18, 45), ("Rugs", 30, 95)],
    "Outdoor": [("Tents", 60, 160), ("Backpacks", 25, 70), ("Bottles", 4, 14), ("Boots", 45, 120)],
    "Beauty": [("Skincare", 8, 28), ("Fragrance", 20, 65), ("Haircare", 5, 17)],
    "Books": [("Fiction", 3, 9), ("Cookery", 6, 18), ("Travel", 5, 14)],
}
_SEGMENTS = ["Consumer", "Corporate", "Small business"]
_CHANNELS = ["Store", "Online", "Click and collect"]


def path() -> Path:
    return data_dir() / "sample_retail.duckdb"


def ensure() -> Path:
    """Create the sample database if it is not there yet. Safe to call from several threads."""
    target = path()
    with _lock:
        if target.exists():
            return target
        temp = target.with_suffix(".building")
        if temp.exists():
            temp.unlink()
        _build(temp)
        temp.replace(target)
    return target


def _build(target: Path) -> None:
    rng = random.Random(20240601)
    stores, products, customers = [], [], []
    store_id = 0
    for region, cities in _REGIONS.items():
        for city in cities:
            store_id += 1
            stores.append([store_id, f"{city} Central", region, "United Kingdom", dt.date(2015 + store_id % 6, 1 + store_id % 12, 1).isoformat()])
    product_id = 0
    for category, items in _CATEGORIES.items():
        for name, cost, price in items:
            product_id += 1
            products.append([product_id, name, category, name, float(cost), float(price)])
    for customer_id in range(1, 801):
        region = rng.choice(list(_REGIONS))
        customers.append([customer_id, rng.choices(_SEGMENTS, [6, 2, 2])[0], rng.choice(_REGIONS[region])])

    orders = []
    day, end = dt.date(2023, 1, 1), dt.date(2025, 6, 30)
    order_id = 0
    region_weight = {"North": 1.0, "South": 1.15, "East": 0.8, "West": 0.7, "London": 1.9}
    channel_weight = [0.55, 0.35, 0.10]
    season = {1: 0.8, 2: 0.8, 3: 0.9, 4: 0.95, 5: 1.0, 6: 1.05, 7: 1.0, 8: 0.95, 9: 1.0, 10: 1.1, 11: 1.45, 12: 1.7}
    while day <= end:
        months = (day.year - 2023) * 12 + day.month
        trend = 1 + 0.018 * months
        weekend = 1.25 if day.weekday() >= 5 else 1.0
        for store in stores:
            expected = 3.2 * trend * season[day.month] * weekend * region_weight[store[2]]
            for _ in range(max(0, int(rng.gauss(expected, math.sqrt(expected))))):
                order_id += 1
                product = rng.choice(products)
                if product[2] == "Electronics" and day.month in (11, 12) and rng.random() < 0.5:
                    product = rng.choice([p for p in products if p[2] == "Electronics"])
                quantity = rng.choices([1, 2, 3, 4], [70, 20, 7, 3])[0]
                discount = rng.choices([0.0, 0.05, 0.1, 0.2], [60, 15, 15, 10])[0]
                revenue = round(product[5] * quantity * (1 - discount), 2)
                orders.append([
                    order_id, day.isoformat(), store[0], product[0], rng.randint(1, 800), quantity, discount,
                    revenue, round(product[4] * quantity, 2), rng.choices(_CHANNELS, channel_weight)[0],
                ])
        day += dt.timedelta(days=1)

    conn = duckdb.connect(str(target))
    try:
        conn.execute("CREATE TABLE stores (store_id INTEGER, store_name VARCHAR, region VARCHAR, country VARCHAR, opened_date DATE)")
        conn.execute("CREATE TABLE products (product_id INTEGER, product_name VARCHAR, category VARCHAR, subcategory VARCHAR, unit_cost DOUBLE, list_price DOUBLE)")
        conn.execute("CREATE TABLE customers (customer_id INTEGER, segment VARCHAR, city VARCHAR)")
        conn.execute(
            "CREATE TABLE orders (order_id INTEGER, order_date DATE, store_id INTEGER, product_id INTEGER, customer_id INTEGER, "
            "quantity INTEGER, discount DOUBLE, revenue DOUBLE, cost DOUBLE, channel VARCHAR)"
        )
        with tempfile.TemporaryDirectory() as folder:
            for name, rows in (("stores", stores), ("products", products), ("customers", customers), ("orders", orders)):
                file = Path(folder) / f"{name}.csv"
                with file.open("w", newline="") as handle:
                    csv.writer(handle).writerows(rows)
                conn.execute(f"COPY {name} FROM '{file}' (FORMAT csv)")
    finally:
        conn.close()
