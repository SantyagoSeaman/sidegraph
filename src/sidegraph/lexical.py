"""Local lexical evidence for the MCP decision listing."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import islice
from types import MappingProxyType
from typing import Literal

type RecordKey = tuple[Literal["decision", "fact"], str]
type QueryRoute = Literal["none", "id", "substring", "literal", "ranked"]
type _Posting = tuple[RecordKey, int, bool]

_ATOM = re.compile(r"[^\W_]+")
_WORD_RUN = re.compile(r"\w+")
_SPAN_LINKS = frozenset((".", "-", "/", "\\", "/.", "\\."))
_PATH_SEPARATORS = ("/", "\\")
_ISSUE = re.compile(r"(?<![a-z0-9])[a-z]+-[0-9]+(?![a-z0-9])")
_ACRONYM = re.compile(r"([A-Z])([A-Z][a-z])")
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_ID = re.compile(r"[0-7][0-9a-hjkmnp-tv-z]{7,25}", re.IGNORECASE | re.ASCII)
_VERSION = re.compile(r"v?[0-9]+(?:\.[0-9]+)+", re.IGNORECASE | re.ASCII)
_STOP_WORDS = (
    "a an and are as at be been being but by can could did do does for from had has have "
    "how i if in into is it its may of on or our should so than that the their them then "
    "there these they this those to was we were what when where which who will with would "
    "you your"
)
_STOP = frozenset(_STOP_WORDS.split())
_WEIGHTS = {
    "title": 5,
    "statement": 4,
    "choice": 3,
    "rejected": 2,
    "consequences": 2,
    "context": 1,
    "source": 1,
}
ANCHOR_WEIGHT = 2
_KEY_CHARS = 1024
_SUFFIX_SEGMENTS = 16


def _normalise(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def _fold(text: str) -> str:
    return _normalise(text.casefold())


def _primary_key(text: str) -> str:
    return " ".join(_ATOM.findall(_fold(_normalise(text))))


def _span_start(text: str, start: int, floor: int) -> int:
    """Include leading dotfile, root and relative path markers from this gap."""
    if start > floor and text[start - 1] == ".":
        start -= 1
    while start > floor and text[start - 1] in _PATH_SEPARATORS:
        start -= 1
        if start == floor or text[start - 1] != ".":
            break
        start -= 1
        if start > floor and text[start - 1] == ".":
            start -= 1
    return start


def _spans(text: str) -> Iterator[str]:
    """Scan disjoint word runs and their gaps once, including separators in paths."""
    left: int | None = None
    end = 0
    for match in _WORD_RUN.finditer(text):
        start, stop = match.span()
        named = bool(match[0].strip("_"))
        if named and left is not None and text[end:start] in _SPAN_LINKS:
            end = stop
            continue
        if left is not None:
            trailing = text[end : end + 1] in _PATH_SEPARATORS
            yield text[left : end + trailing]
        left = _span_start(text, start, end) if named else None
        end = stop
    if left is not None:
        trailing = text[end : end + 1] in _PATH_SEPARATORS
        yield text[left : end + trailing]


def _literal_key(text: str) -> str:
    key = _fold(text).replace("\\", "/").removeprefix("./").rstrip("/")
    if key.startswith("v") and _VERSION.fullmatch(key):
        return key[1:]
    # Keep outer underscores so a special identifier cannot alias an ordinary word.
    return re.sub(r"(?<=[^\W_])_+(?=[^\W_])", "", key)


def _suffix_keys(key: str, separator: str) -> Iterator[str]:
    parts = key.rsplit(separator, _SUFFIX_SEGMENTS)
    for i in range(len(parts) - 1, 0, -1):
        suffix = separator.join(parts[i:])
        if len(suffix) > _KEY_CHARS:
            break
        yield suffix


def _version_prefix(key: str) -> str:
    parts = key.split(".", 2)
    prefix = ".".join(parts[:2])
    return prefix if len(parts) == 3 and len(prefix) <= _KEY_CHARS else ""


def _literal_keys(text: str, *, anchor: bool = False) -> Iterator[str]:
    normal = _normalise(text)
    for span in _spans(normal):
        key = _literal_key(span)
        yield key
        path_span = "/" in span or "\\" in span
        if _VERSION.fullmatch(key):
            if path_span:
                yield f"{key}/"
            if prefix := _version_prefix(key):
                yield prefix
            continue
        yield from _suffix_keys(key, "/")
        basename = key.rsplit("/", 1)[-1]
        # A directory-shaped query can use a path basename or a complete anchor name.
        # A bare word in a record field does not supply that evidence.
        if (path_span or (anchor and span == normal)) and (
            basename == key or len(basename) < _KEY_CHARS
        ):
            yield f"{basename}/"
        if "." in basename:
            if path_span and _VERSION.fullmatch(basename):
                version = basename.removeprefix("v")
                if len(version) <= _KEY_CHARS:
                    yield version
                if prefix := _version_prefix(version):
                    yield prefix
            else:
                yield from _suffix_keys(basename, ".")
        for match in islice(_ISSUE.finditer(key), _SUFFIX_SEGMENTS):
            if match.end() - match.start() <= _KEY_CHARS:
                yield match[0]


def _stem(word: str) -> str:
    if not word.isascii() or not word.isalpha():
        return word
    if word in ("caches", "caching", "cached"):
        return "cache"
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 4 and word.endswith(("sses", "ches", "shes", "xes", "zzes")):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is", "as", "os")):
        word = word[:-1]
    for suffix in ("ation", "ing", "ed"):
        if suffix == "ed" and word.endswith("eed"):
            break
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            root = word[: -len(suffix)]
            if root[-1] == root[-2] and root[-1] in "bdgklmnprt":
                return root[:-1]
            return root
    return word


def _split_identifier_case(text: str) -> str:
    return _CAMEL.sub(r"\1 \2", _ACRONYM.sub(r"\1 \2", text))


def literal_component_words(text: str) -> tuple[str, ...]:
    """Ordered informative words, without the extra postings generated for compounds."""
    split = _split_identifier_case(_normalise(text))
    return tuple(_stem(word) for word in _ATOM.findall(_fold(split)) if word not in _STOP)


def _terms(text: str) -> Iterator[str]:
    for span in _spans(_normalise(text)):
        if _ID.fullmatch(span):
            continue
        folded = _fold(span)
        if _VERSION.fullmatch(folded):
            yield _literal_key(span)
            continue
        if _ISSUE.fullmatch(folded):
            yield folded
            continue
        if folded.startswith("__") and folded.endswith("__"):
            yield folded
        yield from (match[0] for match in _ISSUE.finditer(folded))
        for segment in re.split(r"[./\\]", folded):
            if "-" in segment and not any(_ID.fullmatch(part) for part in _ATOM.findall(segment)):
                yield segment
        parts = _ATOM.findall(span)
        fragments = []
        protected = len(parts) > 1 or "_" in span
        for part in parts:
            if _ID.fullmatch(part):
                continue
            split = _ATOM.findall(_split_identifier_case(part))
            fragments.extend(split)
            if len(split) > 1:
                protected = True
                fragments.append(part)
        for fragment in fragments:
            for term in _ATOM.findall(_fold(fragment)):
                if any(c.isalpha() for c in term) and (protected or term not in _STOP):
                    yield _stem(term)


@dataclass(frozen=True, slots=True)
class Query:
    """A parsed lookup request. The caller resolves ID candidates against visible records."""

    text: str
    route: QueryRoute
    terms: tuple[str, ...] = ()
    primary_key: str = ""
    literal_key: str = ""


def analyse_query(raw: str) -> Query:
    """Choose a route and analyse the ranked surfaces using the same keys as the index."""
    text = raw.strip()
    if not text:
        return Query(text, "none")
    if _ID.fullmatch(text):
        return Query(text, "id")
    normal = _normalise(text)
    has_boundary = bool(_CAMEL.search(normal) or _ACRONYM.search(normal))
    plain = bool(_ATOM.fullmatch(normal)) and not has_boundary
    literal = not plain and next(_spans(normal), None) == normal
    route: QueryRoute = "substring" if plain else "literal" if literal else "ranked"
    literal_key = _literal_key(normal) if literal else ""
    if (
        literal
        and "/" not in literal_key
        and (normal.startswith(("./", ".\\")) or normal.endswith(_PATH_SEPARATORS))
    ):
        literal_key += "/"
    return Query(
        text,
        route,
        tuple(dict.fromkeys(_terms(normal)))[:64],
        _primary_key(normal),
        literal_key,
    )


@dataclass(frozen=True, slots=True)
class SearchDocument:
    """The searchable slice of one effective decision or fact."""

    key: RecordKey
    fields: Mapping[str, str]
    anchors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Evidence:
    """Matched terms and source evidence for one record."""

    score: float
    terms: tuple[str, ...]
    exact: bool
    literal: bool
    anchors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LexicalIndex:
    """An immutable, process-local index of one Store snapshot."""

    _postings: Mapping[str, tuple[_Posting, ...]]
    _lengths: Mapping[RecordKey, float]
    _anchors: Mapping[RecordKey, tuple[str, ...]]
    _exact: Mapping[str, frozenset[RecordKey]]
    _literal: Mapping[str, frozenset[RecordKey]]
    _own_literal: Mapping[str, frozenset[RecordKey]]

    @classmethod
    def build(cls, documents: Iterable[SearchDocument]) -> LexicalIndex:
        """Build postings without graph lookups or writes."""
        postings: dict[str, list[_Posting]] = defaultdict(list)
        lengths: dict[RecordKey, int] = {}
        anchors: dict[RecordKey, tuple[str, ...]] = {}
        exact: dict[str, set[RecordKey]] = defaultdict(set)
        literal: dict[str, set[RecordKey]] = defaultdict(set)
        own_literal: dict[str, set[RecordKey]] = defaultdict(set)
        for doc in documents:
            weights: dict[str, int] = {}
            for field, weight in _WEIGHTS.items():
                value = doc.fields.get(field) or ""
                for term in _terms(value):
                    weights[term] = max(weight, weights.get(term, 0))
                for key in _literal_keys(value):
                    literal[key].add(doc.key)
                    own_literal[key].add(doc.key)
            primary = _primary_key(doc.fields.get("title") or doc.fields.get("statement") or "")
            if primary:
                exact[primary].add(doc.key)
            own_terms = frozenset(weights)
            for anchor in doc.anchors:
                for term in _terms(anchor):
                    weights[term] = max(ANCHOR_WEIGHT, weights.get(term, 0))
                for key in _literal_keys(anchor, anchor=True):
                    literal[key].add(doc.key)
            lengths[doc.key] = len(weights)
            anchors[doc.key] = doc.anchors
            for term, weight in weights.items():
                postings[term].append((doc.key, weight, term in own_terms))
        mean = max(1.0, sum(lengths.values()) / max(1, len(lengths)))
        return cls(
            MappingProxyType({term: tuple(rows) for term, rows in postings.items()}),
            MappingProxyType(
                {key: 1.2 * (0.75 + 0.25 * length / mean) for key, length in lengths.items()}
            ),
            MappingProxyType(anchors),
            MappingProxyType({key: frozenset(rows) for key, rows in exact.items()}),
            MappingProxyType({key: frozenset(rows) for key, rows in literal.items()}),
            MappingProxyType({key: frozenset(rows) for key, rows in own_literal.items()}),
        )

    def anchor_aliases(self, key: RecordKey) -> tuple[str, ...]:
        """Original aliases from the same source as the postings."""
        return self._anchors.get(key, ())

    def evidence(self, query: Query) -> dict[RecordKey, Evidence]:
        """Score matched terms in encounter order and identify exact and literal hits."""
        scores: dict[RecordKey, float] = defaultdict(float)
        matched: dict[RecordKey, list[str]] = defaultdict(list)
        anchor_only: dict[RecordKey, set[str]] = defaultdict(set)
        count = len(self._lengths)
        for term in query.terms:
            hits = self._postings.get(term, ())
            idf = math.log1p((count - len(hits) + 0.5) / (len(hits) + 0.5))
            for key, weight, own in hits:
                scores[key] += idf * (2.2 * weight) / (weight + self._lengths[key])
                matched[key].append(term)
                if not own:
                    anchor_only[key].add(term)
        exact = self._exact.get(query.primary_key, frozenset())
        literal = self._literal.get(query.literal_key, frozenset())
        own_literal = self._own_literal.get(query.literal_key, frozenset())
        literal_anchors = literal - own_literal
        return {
            key: Evidence(
                scores[key],
                tuple(matched[key]),
                key in exact,
                key in literal,
                tuple(
                    alias
                    for alias in self._anchors[key]
                    if anchor_only[key].intersection(_terms(alias))
                    or (
                        key in literal_anchors
                        and query.literal_key in _literal_keys(alias, anchor=True)
                    )
                )
                if key not in own_literal and (key in anchor_only or key in literal_anchors)
                else (),
            )
            for key in scores.keys() | exact | literal
        }
