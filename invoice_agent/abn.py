"""Australian Business Number (ABN) checks.

The ABN checksum algorithm published by the Australian Business Register:

1. Subtract 1 from the first (left-most) digit.
2. Multiply each of the 11 digits by its weight: 10, 1, 3, 5, 7, 9, 11, 13, 15, 17, 19.
3. Sum the products.
4. The ABN is valid if the sum is divisible by 89.
"""
from __future__ import annotations

import re

WEIGHTS = (10, 1, 3, 5, 7, 9, 11, 13, 15, 17, 19)


def normalise_abn(raw: str | None) -> str | None:
    """Strip spaces/punctuation. Returns ``None`` unless exactly 11 digits remain."""
    if not raw:
        return None
    digits = re.sub(r"\D", "", raw)
    return digits if len(digits) == 11 else None


def is_valid_abn(raw: str | None) -> bool:
    abn = normalise_abn(raw)
    if abn is None or abn[0] == "0":
        return False
    digits = [int(d) for d in abn]
    digits[0] -= 1
    return sum(w * d for w, d in zip(WEIGHTS, digits)) % 89 == 0


def format_abn(raw: str) -> str:
    """Format as ``NN NNN NNN NNN`` (the way ABNs are printed)."""
    abn = normalise_abn(raw)
    if abn is None:
        raise ValueError(f"not an 11-digit ABN: {raw!r}")
    return f"{abn[:2]} {abn[2:5]} {abn[5:8]} {abn[8:]}"
