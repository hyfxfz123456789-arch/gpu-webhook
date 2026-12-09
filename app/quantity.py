import re
from decimal import Decimal

NUMBER = re.compile(
    r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))"
    r"((?:[eE][+-]?[0-9]+)|(?:[KMGTPE]i)|[numkMGTPE]?)"
)
DECIMAL_SUFFIXES = {"": 0, "n": -9, "u": -6, "m": -3, "k": 3, "M": 6,
                    "G": 9, "T": 12, "P": 15, "E": 18}
BINARY_SUFFIXES = {f"{unit}i": 1024**power for power, unit in enumerate("KMGTPE", 1)}


def quantity(value: str) -> Decimal:
    """把资源量转换为可比较的值，保留小数精度。"""
    match = NUMBER.fullmatch(value)
    if not match:
        raise ValueError(f"invalid quantity: {value!r}")
    number, suffix = match.groups()
    if suffix in BINARY_SUFFIXES:
        return Decimal(number) * BINARY_SUFFIXES[suffix]
    if suffix in DECIMAL_SUFFIXES:
        return Decimal(number).scaleb(DECIMAL_SUFFIXES[suffix])
    exponent = int(suffix[1:])
    if not -100 <= exponent <= 100:
        raise ValueError("quantity exponent is outside the supported range")
    return Decimal(number).scaleb(exponent)
