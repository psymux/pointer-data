"""Two-line element sets: parsing and checks."""

from __future__ import annotations

import calendar
from dataclasses import dataclass

# Alpha-5 catalogue numbers: a letter replaces the leading digits for
# 100000+, skipping I and O (A=10 ... Z=33).
_ALPHA5 = "ABCDEFGHJKLMNPQRSTUVWXYZ"


def checksum_ok(line: str) -> bool:
    if len(line) < 69 or not line[68].isdigit():
        return False
    total = sum(int(c) if c.isdigit() else 1 if c == "-" else 0 for c in line[:68])
    return total % 10 == int(line[68])


def decode_catnr(field: str) -> int:
    field = field.strip()
    if field and field[0].isalpha():
        return (_ALPHA5.index(field[0].upper()) + 10) * 10000 + int(field[1:])
    return int(field)


@dataclass(frozen=True)
class Tle:
    name: str
    line1: str
    line2: str

    @property
    def catnr(self) -> int:
        return decode_catnr(self.line1[2:7])

    @property
    def epoch_unix(self) -> float:
        yy = int(self.line1[18:20])
        day = float(self.line1[20:32])
        year = 2000 + yy if yy < 57 else 1900 + yy
        return calendar.timegm((year, 1, 1, 0, 0, 0)) + (day - 1) * 86400

    def text(self) -> str:
        return f"{self.name}\n{self.line1}\n{self.line2}\n"


def parse(text: str) -> tuple[list[Tle], int]:
    """Parse 3-line (name, line 1, line 2) TLE text.

    Returns the valid sets and how many candidate sets were rejected
    (bad checksum, or the two lines name different objects).
    """
    lines = [l.rstrip() for l in text.replace("\r", "").split("\n")]
    out: list[Tle] = []
    rejected = 0
    i = 0
    while i + 1 < len(lines):
        l1, l2 = lines[i], lines[i + 1]
        if l1.startswith("1 ") and l2.startswith("2 "):
            name = lines[i - 1].strip() if i > 0 and not lines[i - 1].startswith(("1 ", "2 ")) else ""
            if name.startswith("0 "):
                name = name[2:].strip()
            if checksum_ok(l1) and checksum_ok(l2) and l1[2:7] == l2[2:7]:
                out.append(Tle(name or l1[2:7].strip(), l1, l2))
            else:
                rejected += 1
            i += 2
        else:
            i += 1
    return out, rejected
