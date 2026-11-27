"""Formatting helpers shared by prompts and tools."""

from __future__ import annotations


def format_price(cents: int, currency: str = "BRL") -> str:
    if currency.upper() == "BRL":
        value = f"{cents / 100:,.2f}"
        return "R$ " + value.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{currency} {cents / 100:.2f}"
