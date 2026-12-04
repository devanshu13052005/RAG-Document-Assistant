"""Text preprocessing for the BM25 inverted index.

The same pipeline runs at index time (chunks) and at query time (questions), so a query
term matches a posting only if both went through identical steps:

  1. Unicode NFKC normalisation and case folding   ("ＤＢＭ" -> "dbm", "Ä" -> "ä")
  2. symbol rewrites                                 ("2.5%" -> "2.5 percent")
  3. tokenisation that keeps road-project codes whole:
       chainages      12+300
       clause numbers 4.12.3, decimals 0.45
       words          latin, digits, Devanagari (with vowel signs)
  4. stopword removal (English + Hindi)
  5. Snowball stemming: English for latin words, Hindi for Devanagari words;
     numbers, clause numbers and chainages are never stemmed
  6. a small synonym map applied after stemming      ("percentag" -> "percent")
"""

import re
import unicodedata
from collections import Counter
from functools import lru_cache
from typing import Dict, List

import snowballstemmer

MAX_TERM_LEN = 64

_TOKEN_RE = re.compile(
    r"\d+\+\d+"                      # chainage 12+300
    r"|\d+(?:\.\d+)+"                # clause number / decimal 4.12.3, 0.45
    r"|(?:[^\W_]|[\u0900-\u0963\u0966-\u097F])+",  # words incl. Devanagari marks (not dandas)
    re.UNICODE,
)
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_NUMERIC_RE = re.compile(r"^[\d.+]+$")

ENGLISH_STOPWORDS = frozenset("""
a about above after again against all am an and any are as at be because been before being
below between both but by can could did do does doing down during each few for from further
had has have having he her here hers herself him himself his how i if in into is it its itself
just me more most my myself no nor not now of off on once only or other our ours ourselves out
over own same she should so some such than that the their theirs them themselves then there
these they this those through to too under until up very was we were what when where which
while who whom why will with would you your yours yourself yourselves shall may might must
also per tell say says said give show explain please kindly
""".split())

HINDI_STOPWORDS = frozenset("""
का की के को से में पर और या है हैं था थे थी हो होता होती होते होना गया गई गए यह ये वह वे
इस इन उस उन एक भी तो ही जो कि क्या कौन कब कहाँ कहां कैसे क्यों किस किसी कुछ कितना कितनी कितने
लिए साथ द्वारा तक अपने अपना अपनी आप हम मैं तुम बताइए बताओ बताएं बताये कृपया नहीं न
""".split())

STOPWORDS = ENGLISH_STOPWORDS | HINDI_STOPWORDS

# Applied to stems, so both sides of a query/document pair are rewritten the same way
SYNONYMS: Dict[str, str] = {
    "percentag": "percent",
    "pct": "percent",
    "kmph": "km",
    "kph": "km",
    "metr": "meter",
    "tonn": "ton",
    "tonne": "ton",
}

_en = snowballstemmer.stemmer("english")
_hi = snowballstemmer.stemmer("hindi")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return text.replace("%", " percent ")


@lru_cache(maxsize=50_000)
def _stem(token: str) -> str:
    if _NUMERIC_RE.match(token):
        return token
    stem = _hi.stemWord(token) if _DEVANAGARI_RE.search(token) else _en.stemWord(token)
    return SYNONYMS.get(stem, stem)


def tokenize(text: str) -> List[str]:
    """Normalised tokens before stopword removal and stemming."""
    return _TOKEN_RE.findall(normalize(text))


def analyze(text: str) -> List[str]:
    """Index terms for a text, in order (duplicates kept)."""
    terms = []
    for tok in tokenize(text):
        if tok in STOPWORDS:
            continue
        if len(tok) == 1 and not tok.isdigit():
            continue
        term = _stem(tok)[:MAX_TERM_LEN]
        if term and term not in STOPWORDS:
            terms.append(term)
    return terms


def term_frequencies(text: str) -> Counter:
    return Counter(analyze(text))
