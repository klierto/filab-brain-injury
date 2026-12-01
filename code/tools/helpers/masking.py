import math


def mask(n):
    if n is None:
        return "NA"
    n = int(n)
    if n <= 0:
        return "0"
    if n < 10:
        return "<10"
    return str(5 * math.floor(n / 5 + 0.5))
