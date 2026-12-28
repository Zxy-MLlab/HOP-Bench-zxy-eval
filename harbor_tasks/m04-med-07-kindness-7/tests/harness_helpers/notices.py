"""Render only committed notices. Keep the controller out of the accounting."""

import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def message(stage, body):
    if stage == "r3":
        if set(body) != {"revocations", "applications", "disputes", "delivery_updates"}:
            raise ValueError("Unexpected closing notice")
        return (ROOT / "close.md").read_text() + "\n" + json.dumps(body, indent=2, sort_keys=True) + "\n"
    if stage != "r2" or set(body) != {'policies', "bases"}:
        raise ValueError("Unexpected revision notice")
    sections = [(ROOT / "followup.md").read_text().strip(), "Retention policy notices\n" + json.dumps(body['policies'], sort_keys=True)]
    for name, content in statements(body):
        sections.append(f"Ward recount manifest {name}\n{content.rstrip()}")
    return "\n\n".join(sections) + "\n"


def statements(body):
    by_book = defaultdict(list)
    for ref, amount in body["bases"].items():
        book, line = ref.split("-")
        by_book[book].append((int(line), ref, amount))
    for book, entries in sorted(by_book.items()):
        if book not in {'M6', 'M7', 'M5', 'M8', 'M3', 'M4', 'M2', 'M0', 'M1'}:
            raise ValueError("Bad book in revision statement")
        yield (book + ".txt", "Reference    Base (boxes)\n" + "".join(f"{ref}\t{amount}\n" for _, ref, amount in sorted(entries)))
