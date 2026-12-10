"""Normalize highway names so CSV addresses and routing-API refs compare equal.

    "I-44, EXIT 283 & US-69"  -> ["I44", "US69"]     (CSV address)
    "I 30; US 70"             -> ["I30", "US70"]     (OSRM step ref)

Only Interstates and US routes are recognized. State routes are written too
inconsistently across sources (SR-21 vs IL 21 vs HWY 21) to match reliably.

Letter suffixes are dropped: in "I-81N" the letter is a direction, in "I-35E"
it is a branch. Reducing both to the base number keeps the two sources
consistent; the city-distance check separates branches that run far apart.
"""

import re

_HIGHWAY = re.compile(r"\b(I|US)[\s-]*(\d{1,3})[A-Z]?\b")


def parse_highways(text: str) -> list[str]:
    """Return the normalized Interstate/US-route names in `text`, in order, without duplicates."""
    found: list[str] = []
    for kind, number in _HIGHWAY.findall(text.upper()):
        name = f"{kind}{int(number)}"
        if name not in found:
            found.append(name)
    return found
