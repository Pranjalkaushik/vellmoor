#!/usr/bin/env python3
"""Dice roller. Expressions: 1d20+5, 2d20kh1 (advantage), 2d20kl1 (disadvantage), 4d6kh3, 2d6+1d4-1.
CLI: python3 dice.py 1d20+3 2d6"""
import random
import re
import sys

COUNT = 0  # rolls made so far (ROLLS keeps only the last 50)
ROLLS = []  # every roll made, newest last: (label, result, breakdown) - the UI animates new ones
TERM = re.compile(r"([+-]?)(?:(\d*)d(\d+)(?:(kh|kl)(\d+))?|(\d+))")


def roll(expr, rng=random):
    """Return (total, breakdown_text). Raises ValueError on a bad expression."""
    s = re.sub(r"\s*([+-])\s*", r"\1", expr.strip().lower())  # "2d6 + 3" ok, "2d6 3" rejected
    total, parts, pos = 0, [], 0
    for m in TERM.finditer(s):
        if m.start() != pos or m.end() == m.start():
            break
        if parts and not m.group(1):
            raise ValueError(f"bad dice expression: {expr!r}")
        pos = m.end()
        sign = -1 if m.group(1) == "-" else 1
        if m.group(6):
            n = int(m.group(6))
            total += sign * n
            parts.append(f"{'-' if sign < 0 else '+'}{n}")
            continue
        count, sides = int(m.group(2) or 1), int(m.group(3))
        if not (1 <= count <= 100 and 1 <= sides <= 1000):
            raise ValueError(f"bad dice expression: {expr!r}")
        rolls = [rng.randint(1, sides) for _ in range(count)]
        kept = rolls
        if m.group(4):
            kept = sorted(rolls, reverse=m.group(4) == "kh")[: int(m.group(5))]
        total += sign * sum(kept)
        parts.append(f"{'-' if sign < 0 else '+'}{count}d{sides}{m.group(4) or ''}{m.group(5) or ''}{rolls}")
    if pos != len(s) or not parts:
        raise ValueError(f"bad dice expression: {expr!r}")
    text = " ".join(parts).lstrip("+")
    record(expr, total, text)
    return total, text


def record(label, result, text):
    global COUNT
    COUNT += 1
    ROLLS.append((label, result, text))
    del ROLLS[:-50]


def d20(adv=0, rng=random):
    """Natural d20 with advantage (adv>0) or disadvantage (adv<0). Returns (natural, text)."""
    a, b = rng.randint(1, 20), rng.randint(1, 20)
    nat, text = (max(a, b), f"d20 adv[{a},{b}]") if adv > 0 else (min(a, b), f"d20 dis[{a},{b}]") if adv < 0 else (a, f"d20[{a}]")
    record("d20", nat, text)
    return nat, text


def double_dice(expr):
    """Critical hit: double the number of dice, keep modifiers (5e rule)."""
    return re.sub(r"(\d*)d(\d+)", lambda m: f"{2 * int(m.group(1) or 1)}d{m.group(2)}", expr)


if __name__ == "__main__":
    for e in sys.argv[1:] or ["1d20"]:
        t, txt = roll(e)
        print(f"{e}: {t}   ({txt})")
