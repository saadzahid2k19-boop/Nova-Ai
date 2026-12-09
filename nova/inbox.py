"""Order inbox: turns messy chat messages from neighbours into a clean order list.

In community group buying, the group leader collects orders in a chat group:
"2 bread for 4B pls", "Mrs Tan: milk x3, eggs 1 tray". Gemini reads the messages
and answers in a fixed JSON shape, then each line is matched to a real product.
"""
import json

import pandas as pd

from nova.gemini import generate, text_of

SCHEMA = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "customer": {"type": "string", "description": "Name or flat number; empty if unknown"},
                    "product_number": {"type": "integer", "description": "Number from the catalogue, 0 if none fits"},
                    "asked_for": {"type": "string", "description": "What the message said, word for word"},
                    "quantity": {"type": "number"},
                    "note": {"type": "string", "description": "Anything unclear, a change or a cancellation"},
                },
                "required": ["customer", "product_number", "asked_for", "quantity", "note"],
            },
        },
        "questions": {"type": "array", "items": {"type": "string"},
                      "description": "Things the group leader should check with a customer"},
    },
    "required": ["lines", "questions"],
}

PROMPT = """You read order messages from a neighbourhood chat group for a grocery shop.
Turn them into order lines using ONLY this catalogue (number: name):
{catalogue}

Rules:
- One line per customer per product. If a customer changes or cancels an order later in the chat,
  use the final version and say so in the note.
- Match loosely: "bread" -> White bread loaf, "a tray of eggs" -> Eggs (30), "half a kilo" -> 0.5.
- If nothing in the catalogue fits, use product_number 0 and explain in the note.
- If the quantity is missing, use 1 and note it. Put anything to check with the customer in questions.

Messages:
{messages}"""


def read_orders(messages, products):
    """Returns (order lines table, questions for the group leader)."""
    catalogue = "\n".join(f"{p.item_nbr}: {p.name}" for p in products.itertuples())
    reply = generate([{"role": "user", "parts": [{"text": PROMPT.format(catalogue=catalogue, messages=messages)}]}],
                     json_schema=SCHEMA, temperature=0)
    return parse(text_of(reply), products)


def parse(reply_text, products):
    """Checks Gemini's JSON and joins each line to the real product name."""
    data = json.loads(reply_text)
    lines = pd.DataFrame(data.get("lines", []), columns=["customer", "product_number", "asked_for", "quantity", "note"])
    names = dict(zip(products["item_nbr"], products["name"]))
    lines["product"] = lines["product_number"].map(lambda n: names.get(int(n), "Not in catalogue") if pd.notna(n) else "Not in catalogue")
    lines["quantity"] = pd.to_numeric(lines["quantity"], errors="coerce").fillna(1)
    return lines[["customer", "asked_for", "product", "quantity", "note", "product_number"]], data.get("questions", [])


def totals(lines):
    """Units per product, to add to the shop's order."""
    known = lines[lines["product"].ne("Not in catalogue")]
    return (known.groupby(["product_number", "product"], as_index=False)["quantity"].sum()
            .sort_values("quantity", ascending=False))
