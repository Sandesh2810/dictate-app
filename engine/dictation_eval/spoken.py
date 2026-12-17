"""Spoken punctuation: turn "comma", "full stop", "new line", "inverted comma ... inverted comma"
and the like into the marks themselves, in code, before the AI sees the text.

Why in code: it is the same every time, it works when the AI is slow or offline (the rule-based
cleanup uses it too), and it works with any speech recogniser. Deepgram's own dictation mode is
not used because it turns every "period" and "colon" into a mark ("the trial period",
"colon cancer"); words like those are left to the AI, which sees the whole sentence.

Each command is only converted where it is used as a command. "Put a comma here", "the comma",
"in inverted commas" and "a new line of products" keep their words.

The speech recogniser punctuates on its own as well, so "hello comma how are you" often arrives
as "Hello, comma, how are you?". The recogniser's mark next to a command is dropped and the
command's mark is used instead.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Actions
_MARK = "mark"          # attach a mark to the previous word: . , ? ! ; ...
_NL = "nl"              # line break(s)
_OPEN = "open"          # opening quote or bracket
_CLOSE = "close"        # closing quote or bracket
_TOGGLE = "toggle"      # a quote said the same way to open and close it ("inverted comma")

# (spoken words, action, mark). Longest phrases are matched first.
_COMMANDS: list[tuple[tuple[str, ...], str, str]] = []


def _add(phrases: str, action: str, mark: str) -> None:
    for p in phrases.split("|"):
        _COMMANDS.append((tuple(p.split()), action, mark))


_add("full stop|fullstop|full-stop", _MARK, ".")
_add("question mark", _MARK, "?")
_add("exclamation mark|exclamation point", _MARK, "!")
_add("semicolon|semi colon|semi-colon", _MARK, ";")
_add("comma", _MARK, ",")
_add("ellipsis|dot dot dot", _MARK, "...")
_add("new line|next line|newline", _NL, "\n")
_add("new paragraph|next paragraph", _NL, "\n\n")
_add("open quote|open quotes|begin quote|start quote|open double quote|open double quotes"
     "|open quotation mark|open quotation marks|open inverted comma|open inverted commas"
     "|open double inverted comma|open double inverted commas", _OPEN, '"')
_add("close quote|close quotes|end quote|end quotes|unquote|un-quote|close double quote"
     "|close quotation mark|close quotation marks|close inverted comma|close inverted commas"
     "|end inverted comma|end inverted commas|close double inverted comma"
     "|close double inverted commas", _CLOSE, '"')
_add("inverted comma|inverted commas|double inverted comma|double inverted commas", _TOGGLE, '"')
_add("single inverted comma|single inverted commas|single quote|single quotes", _TOGGLE, "'")
_add("open bracket|open brackets|open parenthesis|open paren|open round bracket|left bracket"
     "|left parenthesis", _OPEN, "(")
_add("close bracket|close brackets|close parenthesis|close paren|close round bracket"
     "|right bracket|right parenthesis", _CLOSE, ")")
_COMMANDS.sort(key=lambda c: -len(c[0]))
_PAIR = {'"': '"', "'": "'", "(": ")"}

# Words that show a command word is being talked about, not said as a command:
# "put a comma", "the full stop", "in inverted commas", "a new line of products".
_NOUN_BEFORE = {
    "a", "an", "the", "this", "that", "these", "those", "one", "each", "every", "no", "any",
    "extra", "missing", "another", "oxford", "serial", "my", "your", "his", "her", "its",
    "their", "our", "in", "with", "without", "use", "using", "uses", "used", "of", "what",
    "which", "whose", "single", "double",
}
_NOUN_AFTER = {"is", "was", "are", "were", "splice", "splices", "separated", "delimited",
               "key", "button", "symbol", "sign", "of"}

# Function words that are never capitalised mid-sentence, so a capital on one straight after a
# dictated comma is the recogniser's (it thought a sentence ended there).
_LOWER_AFTER_COMMA = frozenset("""
a about after all also an and any are as at be because been before but by can could did do
does for from had has have he her here him his how if in into is it its just me my no not now
of on or our she should so some than that the their them then there these they this those to
too up us was we were what when where which while who why will with would you your yours
please thanks thank sorry also however although though still yet maybe
""".split())

_STRIP = ".,;:!?"


def _core(tok: str) -> str:
    return re.sub(r"[^\w'-]", "", tok.lower()).strip("'-")


@dataclass
class SpokenResult:
    text: str
    changed: bool = False
    marks: dict = field(default_factory=dict)  # dictated quotes, brackets and line breaks


def _match(cores: list[str], i: int):
    for words, action, mark in _COMMANDS:
        n = len(words)
        if tuple(cores[i:i + n]) == words:
            return n, action, mark
    return None


def _is_noun_use(cores: list[str], i: int, n: int, action: str) -> bool:
    before = cores[i - 1] if i > 0 else ""
    after = cores[i + n] if i + n < len(cores) else ""
    if action == _NL:
        # "a new line of products", "the next line"
        return before in _NOUN_BEFORE or after == "of"
    if action == _OPEN or action == _CLOSE:
        return before in {"the", "a", "an", "an", "this", "that"}
    return before in _NOUN_BEFORE or after in _NOUN_AFTER


def apply(text: str) -> SpokenResult:
    toks = text.split()
    if not toks:
        return SpokenResult(text)
    cores = [_core(t) for t in toks]
    # A bare "quote" opens a quotation only when "unquote" / "end quote" / "close quote" follows.
    closes = [i for i, c in enumerate(cores)
              if c in ("unquote", "un-quote") or (c == "quote" and i and cores[i - 1] in ("end", "close"))]

    items: list[list] = []  # [kind, text, dictated mark at its end]  kind: word | open | nl
    open_stack: list[str] = []
    cap_next = False
    changed = False
    marks: dict[str, int] = {}
    prev_auto_end = False  # the word before the command ended a sentence on its own

    def last_word():
        for it in reversed(items):
            if it[0] == "word":
                return it
            if it[0] in ("open", "nl"):
                return None
        return None

    def count(m):
        marks[m] = marks.get(m, 0) + 1

    def close_mark(mark, end=""):
        """Attach a closing quote or bracket to the last word. `end` is a sentence end the
        recogniser put on the command itself ("close quote."): kept inside a quote, after a
        bracket."""
        nonlocal changed
        w = last_word()
        if w is None:
            if items and items[-1][0] == "open":  # empty quotes: keep both marks
                items[-1][1] += mark
            return
        if not w[2]:
            w[1] = w[1].rstrip(",;:")
        if end and w[1][-1:] not in ".?!":
            w[1] = w[1] + end + mark if mark != ")" else w[1] + mark + end
        else:
            w[1] += mark
        w[2] = True
        count(mark)
        changed = True

    i = 0
    lower_next = False
    while i < len(toks):
        m = _match(cores, i)
        if m is None and cores[i] == "quote" and closes and any(c > i for c in closes) \
                and not (i and cores[i - 1] in ("end", "close", "a", "the", "this", "that")):
            m = (1, _OPEN, '"')
        if m is not None and not _is_noun_use(cores, i, m[0], m[1]):
            n, action, mark = m
            changed = True
            w = last_word()
            if action == _MARK:
                if w is not None:
                    prev_auto_end = w[1][-1:] in ".?!"
                    if not w[1].endswith(('"', ")", "'")):
                        w[1] = w[1].rstrip(_STRIP)
                    w[1] += mark
                    w[2] = True
                    if mark in ".?!" or mark == "...":
                        cap_next = mark != "..."
                    else:
                        cap_next = False
                        lower_next = prev_auto_end or toks[i + n - 1][-1:] in ".?!"
            elif action == _NL:
                if w is not None and not w[2]:  # the recogniser's comma, not a dictated one
                    w[1] = w[1].rstrip(",;:")
                items.append(["nl", mark, False])
                marks["\n"] = marks.get("\n", 0) + len(mark)
                cap_next = True
            elif action == _OPEN:
                items.append(["open", mark, False])
                open_stack.append(mark)
                count(mark)
            elif action == _CLOSE:
                want = _PAIR.get(mark, mark)
                end = toks[i + n - 1][-1:]
                close_mark(want, end if end in ".?!" else "")
                opener = "(" if mark == ")" else mark
                if opener in open_stack:
                    open_stack.remove(opener)
            elif action == _TOGGLE:
                if mark in open_stack:
                    open_stack.remove(mark)
                    end = toks[i + n - 1][-1:]
                    close_mark(mark, end if end in ".?!" else "")
                else:
                    items.append(["open", mark, False])
                    open_stack.append(mark)
                    count(mark)
            i += n
            continue
        word = toks[i]
        if cap_next and word[:1].isalpha():
            word = word[:1].upper() + word[1:]
        elif lower_next and word[:1].isupper() and word[1:] == word[1:].lower() \
                and _core(word) in _LOWER_AFTER_COMMA:
            word = word[:1].lower() + word[1:]
        cap_next = lower_next = False
        items.append(["word", word, False])
        i += 1

    if not changed:
        return SpokenResult(text)
    for mark in reversed(open_stack):  # a quote or bracket never closed: close it at the end
        close_mark(_PAIR.get(mark, mark))

    out = ""
    for k, (kind, t, _d) in enumerate(items):
        if not out:
            out = t
            continue
        prev = items[k - 1][0]
        if kind == "nl":
            out = out.rstrip(" ") + t
        elif prev in ("open", "nl"):
            out += t
        else:
            out += " " + t
    out = re.sub(r"[ \t]+\n", "\n", out).lstrip(" ")
    if out[:1].isalpha():
        out = out[:1].upper() + out[1:]
    elif out[:1] in "\"'(" and out[1:2].isalpha():
        out = out[0] + out[1].upper() + out[2:]
    return SpokenResult(out, True, marks)


def structural(text: str) -> dict:
    """Quotes, brackets and line breaks in a text, to check the AI kept the dictated ones."""
    return {m: text.count(m) for m in ('"', "(", ")", "\n")}
