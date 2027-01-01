"""Command-line access to the NSO catalogue."""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

from .client import Client
from .errors import NSOError, SelectionError


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="nso-mn")
    parser.add_argument("--lang", choices=("mn", "en"), default="mn")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("ls", help="list a folder")
    listing.add_argument("path", nargs="?", default="")
    search = commands.add_parser("search", help="search whole words")
    search.add_argument("words", nargs="+")
    meta = commands.add_parser("meta", help="show table variables")
    meta.add_argument("path")
    get = commands.add_parser("get", help="download CSV")
    get.add_argument("path")
    get.add_argument("-s", action="append", default=[], metavar="VAR=LABEL[,LABEL...]")
    get.add_argument("--last", type=int)
    get.add_argument("-o", metavar="FILE.csv")
    for command in (listing, search, meta, get):
        command.add_argument("--lang", choices=("mn", "en"), default=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    client = Client(lang=args.lang)
    try:
        if args.command == "ls":
            for node in client.list(args.path):
                suffix = "" if node.is_table else "/"
                print(f"{node.id}{suffix}\t{node.text}")
        elif args.command == "search":
            for hit in client.search(" ".join(args.words)):
                print(f"{hit.path}\t{hit.title}")
        elif args.command == "meta":
            table = client.table(args.path)
            print(table.title)
            for var in table.variables:
                print(f"{var.code} ({var.text}, {len(var.values)})\t{', '.join(var.value_texts[:4])}")
        else:
            selection: dict[str, str | list[str]] = {}
            for item in args.s:
                key, sep, labels = item.partition("=")
                if not sep or not key or not labels:
                    raise SelectionError("Expected -s VAR=LABEL[,LABEL...]")
                selection[key] = "*" if labels == "*" else labels.split(",")
            client.get(args.path, selection, last=args.last).to_csv(args.o or sys.stdout)
    except (NSOError, OSError) as exc:
        print(f"nso-mn: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
