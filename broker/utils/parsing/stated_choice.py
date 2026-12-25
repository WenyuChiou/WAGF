"""Read the option a response states, under ``governance.stable_option_ids``.

The decision is the top-level decision field of the response's one JSON object, and
its value is the number of an option on the menu shown this time. Text without a ``{``
may come before the object (the object is read from the first one); only the end marker,
a code fence or a quote mark may follow it. Nothing
else is read as a decision: not the reasoning, not plain text, not JSON that does not
parse. Any other response gives no option, and the model is asked again.
"""
import json
import re
from typing import Any, Dict, Optional, Sequence, Tuple

#: Starts the warning for a response that states no offered option. The text after
#: it is the reason the format retry gives the model (``broker/core/_retry_loop.py``).
UNOFFERED_CHOICE_PREFIX = "STABLE_OPTION_IDS: "


def read_stated_choice(
    text: str, keywords: Sequence[str], menu: Dict[str, str], end_marker: str = "",
) -> Tuple[Optional[str], Any, Optional[str]]:
    """``(action, stated value, the JSON object's text)``.

    The action is None unless the decision is on ``menu``; the other two are None when
    the response is not one JSON object with a decision.
    """
    start = text.find("{")
    if start < 0:
        return None, None, None
    try:
        # Pairs, not a dict: a dict would hide a decision that is given twice.
        fields, end = json.JSONDecoder(object_pairs_hook=list).raw_decode(text, start)
    except ValueError:
        return None, None, None
    if re.search(r"[^\s`\"]", text[end:].replace(end_marker, "")):
        return None, None, None
    names = {keyword.lower() for keyword in keywords}
    stated = [value for name, value in fields if name.lower() in names]
    if not stated:
        return None, None, None
    numbers = {str(value).strip() if type(value) in (int, str) else None for value in stated}
    action = menu.get(numbers.pop()) if len(numbers) == 1 else None
    return action, stated[0] if len(stated) == 1 else stated, text[start:end]
