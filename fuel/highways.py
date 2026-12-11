"""Normalize highway names so CSV addresses and OSRM refs compare equal:
"I-44, EXIT 283 & US-69" -> ["I44", "US69"], "I 30; US 70" -> ["I30", "US70"].
State routes are ignored (too inconsistent); letter suffixes (I-35E, I-81N) are dropped.
"""

import re

_HIGHWAY = re.compile(r"\b(I|US)[\s-]*(\d{1,3})[A-Z]?\b")


def parse_highways(text: str) -> list[str]:
    found: list[str] = []
    for kind, number in _HIGHWAY.findall(text.upper()):
        name = f"{kind}{int(number)}"
        if name not in found:
            found.append(name)
    return found
