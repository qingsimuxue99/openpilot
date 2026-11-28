"""Combined OEM/external blindspot state from CarState.

The split source fields are filled in card.py.  Keep the fallback so logs and
older CarState schemas that only have left/rightBlindspot still work.
"""


def blindspot_state(carstate, side: str) -> bool:
  if getattr(carstate, "blindspotSplitSourcesValid", False):
    return bool(getattr(carstate, f"{side}BlindspotOem", False)) or \
           bool(getattr(carstate, f"{side}BlindspotOnnx", False))
  return bool(getattr(carstate, f"{side}Blindspot", False))
