"""Memory years in the prompt, as stored or relative to the current year.

An agent type's ``memory.year_labels`` picks how the decision prompt shows the
"Year N:" labels of its memory lines:

- ``absolute`` (the default): as stored, "Year 3: ...".
- ``relative``: against the current year, "This year: ...", "Last year: ...",
  "Two years ago: ...".
- ``relative_with_year``: the same with the year kept in brackets,
  "Last year (2022): ...", for a case whose prompt also names the calendar year.

``memory.year_labels_env_key`` names the environment value that holds the
current year, in the same unit as the stored labels (default
``current_year``).

Only the prompt text changes; the stored memory keeps "Year N:". A "Year N:"
label is relabelled where a memory line starts with it, or where it follows
": " or ". " inside the line (the year facts of a reflection), and a
reflection's "(written in Year N)" becomes "(written last year)". A label for a
year after the current one, or a "Year N" anywhere else, is left as it is.

A case that stores calendar years (irrigation: "Year 2023:", a reflection
"(written in 2027): 2020: you asked for ...") uses ``relative_with_year``;
two more forms are then relabelled: "(written in 2027)" becomes "(written
last year, in 2027)", and a bare four-digit year label that starts a program
fact inside a line, after ": " or ". ", becomes "Seven years ago (2020):".
Only a year from 1900 to 2199 followed by a colon and a space counts, and the
text after a reflection's "My thoughts:" (the model's own words) is left as it
is, so a figure such as "1,853 acre-ft" or "2,000:" is never touched.
``restore_absolute_years`` undoes a ``relative_with_year`` prompt for the
readers that audit rendered prompts.
"""
from __future__ import annotations

import re
from typing import Optional

YEAR_LABELS_ABSOLUTE = "absolute"
YEAR_LABELS_RELATIVE = "relative"
YEAR_LABELS_RELATIVE_WITH_YEAR = "relative_with_year"
YEAR_LABELS = (YEAR_LABELS_ABSOLUTE, YEAR_LABELS_RELATIVE, YEAR_LABELS_RELATIVE_WITH_YEAR)
DEFAULT_YEAR_LABELS_ENV_KEY = "current_year"

_NUMBER_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six",
                 7: "seven", 8: "eight", 9: "nine", 10: "ten"}

# A label at the start of a bullet ("- Year 3:", "  - Year 3:"), or after ": " or ". " in a line.
_LABEL = re.compile(r"(^[ \t]*- |: |\. )Year (\d+):", re.MULTILINE)
_WRITTEN = re.compile(r"\(written in (?:Year (\d+)|(\d{4}))\)")
# A bare calendar-year label after ": " or ". " (a program fact of a reflection).
_BARE = re.compile(r"(: |\. )((?:19|20|21)\d{2}):(?= )")
# Where the model's own words start in a stored reflection (reflection.py:
# STORED_REFLECTION_LABEL and LEGACY_STORED_REFLECTION_LABELS).
_LESSON_START = re.compile(r" (?:My thoughts|Looking back|Lesson): ")
_BULLET = re.compile(r"[ \t]*- ")

_PHRASE = r"(?:This year|Last year|[A-Z][a-z]+ years ago|\d+ years ago)"
_RELABELLED = re.compile(r"(^[ \t]*- |: |\. )" + _PHRASE + r" \((\d{4})\):", re.MULTILINE)
_RELABELLED_WRITTEN = re.compile(
    r"\(written (?:this year|last year|[a-z]+ years ago|\d+ years ago), in (\d{4})\)")


def relative_year_phrase(year: int, current_year: int) -> Optional[str]:
    """"this year", "last year", "two years ago", "15 years ago"; None for a later year."""
    k = int(current_year) - int(year)
    if k < 0:
        return None
    if k == 0:
        return "this year"
    if k == 1:
        return "last year"
    return f"{_NUMBER_WORDS.get(k, str(k))} years ago"


def _check_style(style: str) -> None:
    if style not in YEAR_LABELS:
        raise ValueError(f"memory.year_labels must be one of {list(YEAR_LABELS)}; got {style!r}.")


def relabel_years(text: str, current_year: Optional[int], style: str) -> str:
    """``text`` (a formatted memory block) with its year labels in ``style``.

    Raises ``ValueError`` for an unknown style, or when a label must be
    rewritten and ``current_year`` is None (the prompt would otherwise show a
    mix the run did not ask for)."""
    _check_style(style)
    if style == YEAR_LABELS_ABSOLUTE or not text:
        return text
    if current_year is None:
        if _LABEL.search(text) or _WRITTEN.search(text) or _BARE.search(text):
            raise ValueError(
                f"memory.year_labels is {style!r} but the current year is not known: "
                "set memory.year_labels_env_key to the environment value that holds it."
            )
        return text
    with_year = style == YEAR_LABELS_RELATIVE_WITH_YEAR

    def written(m: re.Match) -> str:
        year = m.group(1) or m.group(2)
        phrase = relative_year_phrase(int(year), current_year)
        if phrase is None:
            return m.group(0)
        return f"(written {phrase}, in {year})" if with_year else f"(written {phrase})"

    def label(m: re.Match) -> str:
        phrase = relative_year_phrase(int(m.group(2)), current_year)
        if phrase is None:
            return m.group(0)
        phrase = phrase[0].upper() + phrase[1:]
        if with_year:
            phrase = f"{phrase} ({m.group(2)})"
        return f"{m.group(1)}{phrase}:"

    def bare(m: re.Match) -> str:
        phrase = relative_year_phrase(int(m.group(2)), current_year)
        if phrase is None:
            return m.group(0)
        phrase = phrase[0].upper() + phrase[1:]
        if with_year:
            phrase = f"{phrase} ({m.group(2)})"
        return f"{m.group(1)}{phrase}:"

    # The model's own words after "My thoughts:" are not program facts; they
    # can run onto later lines, so they last until the next bullet line.
    text = _LABEL.sub(label, _WRITTEN.sub(written, text))
    out, in_lesson = [], False
    for line in text.split("\n"):
        if _BULLET.match(line):
            in_lesson = False
        if in_lesson:
            out.append(line)
            continue
        lesson = _LESSON_START.search(line)
        cut = lesson.start() if lesson else len(line)
        out.append(_BARE.sub(bare, line[:cut]) + line[cut:])
        in_lesson = lesson is not None
    return "\n".join(out)


def restore_absolute_years(text: str, inline_label: str = "") -> str:
    """Undo ``relative_with_year`` on a rendered memory block.

    "- Last year (2022): ..." becomes "- Year 2022: ...", "(written last year,
    in 2027)" becomes "(written in 2027)", and "Seven years ago (2020):"
    inside a line becomes ``inline_label`` + "2020:" (irrigation stores a bare
    "2020:"). Text with none of these forms is returned unchanged, so a reader
    can apply it to an absolute prompt too."""
    if not text:
        return text

    def label(m: re.Match) -> str:
        if m.group(1).endswith("- "):
            return f"{m.group(1)}Year {m.group(2)}:"
        return f"{m.group(1)}{inline_label}{m.group(2)}:"

    text = _RELABELLED.sub(label, text)
    return _RELABELLED_WRITTEN.sub(lambda m: f"(written in {m.group(1)})", text)

