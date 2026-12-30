"""Store and product reference data, shipped in the image and loaded into BigQuery."""
import csv
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

SEEDS = Path(__file__).parent / "seeds"


@dataclass(frozen=True)
class Reference:
    stores: frozenset   # in-store ids only; WEB never sends files
    prices: dict        # product_id -> list price

    @classmethod
    def load(cls):
        with open(SEEDS / "dim_store.csv", newline="") as f:
            stores = frozenset(r["store_id"] for r in csv.DictReader(f) if r["channel"] == "in_store")
        with open(SEEDS / "dim_product.csv", newline="") as f:
            prices = {r["product_id"]: Decimal(r["list_price"]) for r in csv.DictReader(f)}
        return cls(stores, prices)
