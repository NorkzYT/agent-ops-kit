STANDARD = 0.10
REDUCED = 0.05


def tax(amount, rate=STANDARD):
    return round(amount * rate, 2)
