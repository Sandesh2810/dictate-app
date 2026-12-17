"""Sound-alike matching against the personal word list.

The speech recogniser can only be told about the first 100 or so words of the list (Deepgram's
keyterm limit), and the AI prompt carries a trimmed list too. A list of 2,000 names, genes,
drugs and products would mostly go unused. This module looks through the whole list after the
recogniser has finished: any word or run of up to five words in the transcript that SOUNDS
like a list entry but is spelled differently ("next era" for Nexura, "bracket one" for BRCA1,
"rexivo" for Rxivo) becomes a hint to the AI. The AI decides from the sentence whether the
hint is right, so a coincidental match changes nothing.

Matching uses a phonetic key (a simplified Metaphone: consonant sounds, vowels dropped) and
allows one sound of difference for longer keys. An index of every key and every key with one
sound deleted makes each lookup a few dictionary hits, so a list of thousands of entries costs
well under a millisecond per dictation.
"""
from __future__ import annotations

import functools
import re

_DIGITS = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five",
           "6": "six", "7": "seven", "8": "eight", "9": "nine"}

# Spoken letters, so "BRCA" can match "b r c a" and "PGx" can match "p g x".
_LETTERS = {"a": "ay", "b": "bee", "c": "see", "d": "dee", "e": "ee", "f": "ef", "g": "jee",
            "h": "aych", "i": "eye", "j": "jay", "k": "kay", "l": "el", "m": "em", "n": "en",
            "o": "oh", "p": "pee", "q": "kyoo", "r": "ar", "s": "es", "t": "tee", "u": "yoo",
            "v": "vee", "w": "dubalyoo", "x": "eks", "y": "wy", "z": "zed"}

_COMMON = frozenset("""
a about after all also am an and any are as at be because been before but by can could did do
does for from had has have he her here him his how i if in into is it its just me my no not now
of off on or our out she should so some than that the their them then there these they this
those to too up us was we were what when where which while who why will with would you your
yes ok okay well very really one two three four five six seven eight nine ten get got go
going know think make want see say said new good back way thing time right let
""".split())


# Common words that are also how letters and digits are said inside a code ("cyp two d six").
_SPOKEN_PARTS = frozenset(_DIGITS.values()) | {"a", "i"}


def phonetic(word: str) -> str:
    """A rough sound key: 'Nexura' -> 'NKSR', 'next era' (said as one) -> 'NKSTR'."""
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return ""
    w = w.replace("x", "ks")
    for a, b in (("ph", "f"), ("ck", "k"), ("sch", "sk"), ("tch", "$"), ("ch", "$"),
                 ("sh", "$"), ("th", "0"), ("dg", "j"), ("gh", ""), ("kn", "n"), ("wr", "r"),
                 ("qu", "kw"), ("wh", "w")):
        w = w.replace(a, b)
    w = re.sub(r"c(?=[eiy])", "s", w)
    w = w.translate(str.maketrans({"c": "k", "q": "k", "z": "s", "v": "f"}))
    first = w[0]
    rest = re.sub(r"[aeiouyhw]", "", w[1:])
    key = (first if first not in "aeiouyhw" else "A") + rest
    return re.sub(r"(.)\1+", r"\1", key).upper()


def _spoken_form(term: str) -> list[str]:
    """Ways a term can be said: as written, and for codes such as BRCA1 or PGx, letter by
    letter with the digits as words."""
    forms = [term]
    parts = re.findall(r"[A-Za-z]+|\d", term)
    if any(p.isdigit() for p in parts) or (term.isupper() and len(term) <= 6) \
            or re.search(r"[a-z][A-Z]", term):
        said = []
        for p in parts:
            if p.isdigit():
                said.append(_DIGITS[p])
            elif p.isupper() or len(p) <= 2:
                said.extend(_LETTERS.get(ch.lower(), ch) for ch in p)
            else:
                said.append(p)
        forms.append(" ".join(said))
        # also the letters read as a word with the digits spoken ("brca one")
        forms.append(" ".join(_DIGITS.get(p, p) for p in parts))
    return forms


def _key(text: str) -> str:
    return phonetic(text.replace(" ", ""))  # words run together, as they are heard


def _deletes(key: str) -> set[str]:
    return {key[:i] + key[i + 1:] for i in range(len(key))}


@functools.lru_cache(maxsize=4)
def _index(terms: tuple[str, ...]):
    exact: dict[str, list[str]] = {}
    near: dict[str, list[str]] = {}
    for t in terms:
        for form in _spoken_form(t):
            k = _key(form)
            if len(k) < 3:
                continue  # too short to match safely
            exact.setdefault(k, []).append(t)
            if len(k) >= 4:
                for d in _deletes(k):
                    near.setdefault(d, []).append(t)
    return exact, near


def hints(text: str, terms, limit: int = 8) -> list[tuple[str, str]]:
    """[(what was heard, list entry it may be)] for words that sound like a list entry but are
    spelled differently. Exact spellings (any case) are not hints."""
    if not terms or not text:
        return []
    terms = tuple(terms)
    exact, near = _index(terms)
    lower_terms = {t.lower() for t in terms}
    words = text.split()
    clean = [re.sub(r"[^\w'-]", "", w) for w in words]
    out: list[tuple[str, str]] = []
    used: set[int] = set()
    for n in (5, 4, 3, 2, 1):
        for i in range(len(clean) - n + 1):
            span = range(i, i + n)
            if any(j in used for j in span):
                continue
            chunk = [clean[j] for j in span]
            if not all(chunk):
                continue
            heard = " ".join(chunk)
            if heard.lower() in lower_terms:
                for j in span:
                    used.add(j)
                continue
            if all(c.lower() in _COMMON for c in chunk):
                continue  # "and then" sounding like a name is far more often just "and then"
            if n > 1 and (chunk[0].lower() in _COMMON - _SPOKEN_PARTS
                          or chunk[-1].lower() in _COMMON - _SPOKEN_PARTS):
                continue  # "to rexivo": the shorter span without "to" is the real match
            k = _key(heard)
            if len(k) < 3:
                continue
            found = exact.get(k)
            # One sound of difference is allowed only for keys long enough to be distinctive,
            # and for a single word only from five sounds up ("next" is not "Nexura").
            if not found and len(k) >= (5 if n == 1 else 4):
                cands: list[str] = list(near.get(k, []))
                for d in _deletes(k):
                    cands += exact.get(d, []) + near.get(d, [])
                found = [t for t in dict.fromkeys(cands)
                         if abs(len(_key(t)) - len(k)) <= 1 or any(
                             abs(len(_key(f)) - len(k)) <= 1 for f in _spoken_form(t))]
            if not found:
                continue
            term = found[0]
            if term.lower() == heard.lower():
                continue
            out.append((heard, term))
            for j in span:
                used.add(j)
            if len(out) >= limit:
                return out
    return out
