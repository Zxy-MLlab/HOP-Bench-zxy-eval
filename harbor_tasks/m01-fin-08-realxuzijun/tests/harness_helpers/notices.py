"""Render only committed notices. Keep the controller out of the accounting."""

import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def message(stage, body):
    if stage == "r3":
        if set(body) != {"revocations", "applications", "disputes", "delivery_updates"}:
            raise ValueError("Unexpected closing notice")
        return (ROOT / "close.md").read_text() + "\n" + json.dumps(body, indent=2, sort_keys=True) + "\n"
    if stage != "r2" or set(body) != {'rebates', "bases"}:
        raise ValueError("Unexpected revision notice")
    sections = [(ROOT / "followup.md").read_text().strip(), "FX rebate notices\n" + json.dumps(body['rebates'], sort_keys=True)]
    for name, content in statements(body):
        sections.append(f"Credit-note schedule {name}\n{content.rstrip()}")
    return "\n\n".join(sections) + "\n"


def statements(body):
    by_book = defaultdict(list)
    for ref, amount in body["bases"].items():
        book, line = ref.split("-")
        by_book[book].append((int(line), ref, amount))
    for book, entries in sorted(by_book.items()):
        if book not in {'E4', 'E7', 'E0', 'E2', 'E3', 'E1', 'E6', 'E5'}:
            raise ValueError("Bad book in revision statement")
        yield (book + ".txt", "Reference    Base (pence)\n" + "".join(f"{ref}\t{amount}\n" for _, ref, amount in sorted(entries)))
