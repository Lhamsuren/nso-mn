"""Decode dense and sparse JSON-stat 2 datasets."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from itertools import product
from math import prod
from typing import Any

from .errors import NSOError
from .models import Dataset, Dimension, Row


def _codes(index: Any, size: int) -> list[str]:
    if isinstance(index, dict):
        if any(type(i) is not int for i in index.values()) or sorted(index.values()) != list(range(size)):
            raise ValueError("invalid category positions")
        index = sorted(index, key=index.__getitem__)
    if (not isinstance(index, list) or len(index) != size
            or not all(isinstance(c, str) for c in index) or len(set(index)) != size):
        raise ValueError("invalid category index")
    return index


def parse(data: dict[str, Any], path: str, decimal: bool = False,
          *, limit: int = 100_000) -> tuple[Dataset, list[tuple[str, ...]]]:
    """Return observations and their category coordinates for merging chunks."""
    try:
        ids, sizes = data["id"], data["size"]
        if (not isinstance(ids, list) or not isinstance(sizes, list)
                or len(ids) != len(sizes) or len(set(ids)) != len(ids)
                or not all(isinstance(i, str) for i in ids)
                or any(type(s) is not int or s < 1 for s in sizes)):
            raise ValueError("inconsistent id and size")
        count = prod(sizes)
        if count > limit:
            raise ValueError("response exceeds cell limit")
        values = data["value"]
        if isinstance(values, dict):
            dense = [None] * count
            for key, value in values.items():
                if not key.isdecimal() or int(key) >= count:
                    raise ValueError("invalid sparse cell")
                dense[int(key)] = value
            values = dense
        if not isinstance(values, list) or len(values) != count:
            raise ValueError("value length differs from product of sizes")

        dimensions: list[Dimension] = []
        axes: list[list[str]] = []
        labels: list[dict[str, str]] = []
        for code, size in zip(ids, sizes):
            dim = data["dimension"][code]
            category = dim["category"]
            lookup = category.get("label", {})
            axes.append(_codes(category.get("index", list(lookup)), size))
            labels.append(lookup)
            dimensions.append(Dimension(code, dim.get("label") or code))
        names = [d.text for d in dimensions]
        if len(set(names + ["value"])) != len(names) + 1:
            raise ValueError("duplicate column name")

        rows: list[Row] = []
        coordinates = list(product(*axes))
        for keys, value in zip(coordinates, values):
            row: Row = {name: lookup.get(key, key)
                        for name, lookup, key in zip(names, labels, keys)}
            if value is None:
                row["value"] = None
            else:
                row["value"] = Decimal(str(value)) if decimal else float(value)
            rows.append(row)
        return Dataset(path, data.get("label", ""), data.get("updated"),
                       dimensions, rows), coordinates
    except (KeyError, TypeError, AttributeError, ValueError, InvalidOperation, OverflowError) as exc:
        raise NSOError(f"Invalid JSON-stat response: {exc}") from exc
