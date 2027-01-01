"""Catalogue entries, table metadata and tidy results."""

from __future__ import annotations

import csv
import os
from dataclasses import dataclass
from decimal import Decimal
from difflib import get_close_matches
from typing import TYPE_CHECKING, ClassVar, Iterator, TextIO, Union

from .errors import SelectionError

if TYPE_CHECKING:
    import pandas

Row = dict[str, Union[str, float, Decimal, None]]


@dataclass(frozen=True)
class Node:
    """Folder or table with a reusable full path."""

    id: str
    type: str
    text: str
    path: str
    updated: str | None = None

    @property
    def is_table(self) -> bool:
        """Whether this entry can be downloaded."""
        return self.type == "t"


@dataclass(frozen=True)
class SearchHit:
    """A ranked match with its folder and full table path."""

    table_id: str
    folder_path: str
    title: str
    score: float
    published: str | None
    path: str


@dataclass(frozen=True)
class Variable:
    """A PxWeb variable with parallel category codes and labels."""

    code: str
    text: str
    values: list[str]
    value_texts: list[str]
    elimination: bool = False
    time: bool = False

    def code_for(self, label_or_code: str) -> str:
        """Resolve a category, giving exact codes precedence."""
        if label_or_code in self.values:
            return label_or_code
        if label_or_code in self.value_texts:
            return self.values[self.value_texts.index(label_or_code)]
        matches = get_close_matches(label_or_code, self.value_texts + self.values)
        hint = f". Did you mean {', '.join(matches)}?" if matches else ""
        raise SelectionError(f"Unknown value {label_or_code!r} for {self.text}{hint}")


@dataclass(frozen=True)
class Table:
    """Metadata in server dimension order."""

    path: str
    title: str
    variables: list[Variable]

    def variable(self, code_or_text: str) -> Variable:
        """Look up a variable by code or display text."""
        for attr in ("code", "text"):
            for var in self.variables:
                if getattr(var, attr) == code_or_text:
                    return var
        raise SelectionError(f"Unknown variable {code_or_text!r}")


@dataclass(frozen=True)
class Dimension:
    """A result column's code and display name."""

    code: str
    text: str


@dataclass
class Dataset:
    """Labelled observations in row-major order."""

    table_path: str
    title: str
    updated: str | None
    dimensions: list[Dimension]
    rows: list[Row]
    source: ClassVar[str] = "Source: National Statistics Office of Mongolia (1212.mn), CC BY 4.0"

    def __len__(self) -> int:
        return len(self.rows)

    def __iter__(self) -> Iterator[Row]:
        return iter(self.rows)

    def to_records(self) -> list[Row]:
        """Return independent copies of the observations."""
        return [row.copy() for row in self]

    def _columns(self) -> list[str]:
        return [d.text for d in self.dimensions] + ["value"]

    def to_csv(self, path_or_buffer: str | os.PathLike[str] | TextIO) -> None:
        """Write CSV with a BOM to a UTF-8 file or text stream."""
        if isinstance(path_or_buffer, (str, os.PathLike)):
            with open(path_or_buffer, "w", encoding="utf-8", newline="") as stream:
                self.to_csv(stream)
            return
        path_or_buffer.write("\ufeff")
        writer = csv.DictWriter(path_or_buffer, self._columns(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(self)

    def to_pandas(self) -> pandas.DataFrame:
        """Build a DataFrame using the optional pandas extra."""
        try:
            import pandas as pd
        except ImportError as exc:
            raise ImportError("Install pandas with pip install 'nso-mn[pandas]'") from exc
        return pd.DataFrame.from_records(self.rows, columns=self._columns())
