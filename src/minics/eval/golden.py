"""Golden queries and spans for the evaluation harness.

A golden span identifies the unit of evidence a query must retrieve.  It can be
expressed in three interchangeable ways:

* ``unit`` + ``doc_id`` — e.g. ``unit="art. 68"``, ``doc_id=1`` (or the
  document title when the caller does not track numeric ids),
* ``unit_id`` — the exact retriever identifier (chunk / vector id),
* ``start``/``end`` — character offsets inside the source document.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

_ARTICLE_RE = re.compile(r"^(?:art(?:iculo|\.)?|precepto|§)\s*([0-9]+[a-z]*)")
_UNIT_PUNCT = re.compile(r"[^a-z0-9§. ]+")


def normalize_unit(value: str) -> str:
    """Normalise a unit label so ``Artículo 68`` and ``art. 68`` compare equal."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower().strip()
    # Heading trails look like "Ley 58/2003 › Título II › Artículo 68. …".
    if "›" in text:
        text = text.rsplit("›", 1)[1].strip()
    if not text:
        return ""
    match = _ARTICLE_RE.match(text)
    if match:
        return f"art. {match.group(1)}"
    text = _UNIT_PUNCT.sub(" ", text)
    return " ".join(text.split())


def units_match(candidate: str, golden: str) -> bool:
    """True when two unit labels refer to the same precept."""
    left, right = normalize_unit(candidate), normalize_unit(golden)
    if not left or not right:
        return False
    if left == right:
        return True
    # "art. 68" matches "art. 68 plazo de prescripcion" (golden may add a title).
    for short, long in ((left, right), (right, left)):
        if long.startswith(short) and len(long) > len(short):
            separator = long[len(short)]
            if separator in (" ", ":", "-", "—", "–", ".", ","):
                return True
    return False


@dataclass
class GoldenSpan:
    """One evidence span of a golden query."""

    unit: str = ""
    doc_id: int | str | None = None
    unit_id: str = ""
    start: int | None = None
    end: int | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> GoldenSpan:
        return cls(
            unit=str(data.get("unit") or ""),
            doc_id=data.get("doc_id", data.get("document_id")),
            unit_id=str(data.get("unit_id") or data.get("chunk_id") or ""),
            start=data.get("start", data.get("start_offset")),
            end=data.get("end", data.get("end_offset")),
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if self.unit:
            payload["unit"] = self.unit
        if self.doc_id is not None:
            payload["doc_id"] = self.doc_id
        if self.unit_id:
            payload["unit_id"] = self.unit_id
        if self.start is not None:
            payload["start"] = int(self.start)
        if self.end is not None:
            payload["end"] = int(self.end)
        return payload

    def matches(self, hit: Mapping[str, Any]) -> bool:
        """Whether a retrieved hit covers this span."""
        if self.unit_id and str(hit.get("chunk_id") or hit.get("id") or "") == self.unit_id:
            return True
        if self.unit:
            hit_unit = hit_unit_label(hit)
            if units_match(hit_unit, self.unit) and self._doc_matches(hit):
                return True
        if self.start is not None and self.end is not None and self._doc_matches(hit):
            hit_start = hit.get("start_offset", hit.get("start"))
            hit_end = hit.get("end_offset", hit.get("end"))
            if hit_start is not None and hit_end is not None:
                if int(hit_start) <= int(self.start) and int(self.end) <= int(hit_end):
                    return True
        return False

    def _doc_matches(self, hit: Mapping[str, Any]) -> bool:
        if self.doc_id is None:
            return True
        hit_doc = hit.get("document_id", hit.get("doc_id"))
        if hit_doc is not None and str(hit_doc) == str(self.doc_id):
            return True
        title = str(hit.get("document_title") or hit.get("title") or "")
        return bool(title) and title == str(self.doc_id)


def hit_unit_label(hit: Mapping[str, Any]) -> str:
    """Best-effort unit label for a hit dict (unit, metadata.unit, heading)."""
    metadata = hit.get("metadata") or {}
    for candidate in (
        hit.get("unit"),
        metadata.get("unit") if isinstance(metadata, Mapping) else "",
        hit.get("heading"),
        metadata.get("heading") if isinstance(metadata, Mapping) else "",
    ):
        if candidate:
            return str(candidate)
    return ""


@dataclass
class GoldenQuery:
    """A golden evaluation query."""

    id: str
    query: str
    spans: list[GoldenSpan] = field(default_factory=list)
    out_of_corpus: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> GoldenQuery:
        spans = [
            span if isinstance(span, GoldenSpan) else GoldenSpan.from_dict(span)
            for span in (data.get("spans") or data.get("golden_spans") or [])
        ]
        return cls(
            id=str(data.get("id") or data.get("query") or ""),
            query=str(data.get("query") or ""),
            spans=spans,
            out_of_corpus=bool(data.get("out_of_corpus") or data.get("honesty") is True),
            metadata=dict(data.get("metadata") or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "query": self.query,
            "spans": [span.to_dict() for span in self.spans],
            "out_of_corpus": self.out_of_corpus,
        }


def coerce_golden(golden: Iterable[GoldenQuery | Mapping[str, Any]]) -> list[GoldenQuery]:
    return [
        item if isinstance(item, GoldenQuery) else GoldenQuery.from_dict(item)
        for item in golden
    ]
