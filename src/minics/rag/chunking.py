"""Markdown-aware chunking: flat and hierarchical (structure-aware).

Chunks are the unit of retrieval.  The **flat** splitter (:func:`split_markdown`)
splits on markdown headings and falls back to a recursive splitter for sections
that are still too large.

The **hierarchical** splitter (:func:`split_hierarchical`) builds the three
levels a legal/structured document has::

    document → section (h1..h4) → precept / chunk (leaf)

Leaves are what gets embedded and retrieved (small units); every leaf carries a
``parent_key`` back to its section parent so retrieval can expand the small unit
into the parent text with its heading route (small-to-big).  Legal precepts
(``Artículo 68``, ``Art. 68``, ``§ 3`` — as a heading or a plain line) are
first-class units: ``Chunk.unit == "art. 68"`` and ``Chunk.level == "precept"``.
Both splitters record exact ``start``/``end`` character offsets in the source
markdown so evaluation spans can be matched without re-scanning text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

DEFAULT_HEADERS: tuple[tuple[str, str], ...] = (
    ("#", "h1"),
    ("##", "h2"),
    ("###", "h3"),
    ("####", "h4"),
)

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_PRECEPT_RE = re.compile(r"^(?:art(?:[íi]culo|\.)|precepto|§)\s*([0-9]+[a-z]*)", re.IGNORECASE)


@dataclass
class Chunk:
    index: int
    text: str
    heading: str = ""
    tokens: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    #: Precept label for legal units (``"art. 68"``), empty for plain chunks.
    unit: str = ""
    #: ``"precept"`` | ``"chunk"`` for leaves, ``"section"`` | ``"document"`` for parents.
    level: str = "chunk"
    #: Key of the parent section (``Chunk.key`` of the parent) for small-to-big.
    parent_key: str = ""
    #: Own key when this chunk is a parent section.
    key: str = ""
    #: Character offsets in the source markdown (``markdown[start:end] == text``).
    start: int = 0
    end: int = 0


@dataclass
class Hierarchy:
    """Leaves (embedded/retrieved) plus section parents (expansion)."""

    units: list[Chunk] = field(default_factory=list)
    parents: list[Chunk] = field(default_factory=list)

    def parent_for(self, unit: Chunk) -> Chunk | None:
        if not unit.parent_key:
            return None
        for parent in self.parents:
            if parent.key == unit.parent_key:
                return parent
        return None


def estimate_tokens(text: str) -> int:
    """Cheap, model-agnostic token estimate (~4 chars/token)."""
    return max(1, len(text) // 4)


def precept_label(title: str) -> str:
    """Return ``"art. 68"`` for a precept title/line, or ``""`` if not a precept."""
    match = _PRECEPT_RE.match((title or "").strip())
    if not match:
        return ""
    return f"art. {match.group(1).lower()}"


def _heading_trail(metadata: dict[str, Any]) -> str:
    parts = [metadata.get(key) for key in ("h1", "h2", "h3", "h4")]
    return " › ".join(str(p) for p in parts if p)


def _trim_range(markdown: str, start: int, end: int) -> tuple[int, int]:
    """Shrink ``[start, end)`` so it excludes leading/trailing whitespace."""
    start = max(0, min(start, len(markdown)))
    end = max(start, min(end, len(markdown)))
    while start < end and markdown[start].isspace():
        start += 1
    while end > start and markdown[end - 1].isspace():
        end -= 1
    return start, end


def _recursive_pieces(text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
    if len(text) <= chunk_size:
        return [text]
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
    )
    return [piece for piece in splitter.split_text(text) if piece.strip()]


def split_markdown(
    markdown: str,
    *,
    chunk_size: int = 1000,
    chunk_overlap: int = 150,
) -> list[Chunk]:
    """Split markdown into overlapping, heading-aware chunks (flat mode)."""
    text = (markdown or "").strip()
    if not text:
        return []

    from langchain_text_splitters import (
        MarkdownHeaderTextSplitter,
        RecursiveCharacterTextSplitter,
    )

    header_splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=[(symbol, name) for symbol, name in DEFAULT_HEADERS],
        strip_headers=False,
    )
    recursive = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
    )

    sections = header_splitter.split_text(text)
    if not sections:
        sections = []

    chunks: list[Chunk] = []
    cursor = 0
    for section in sections:
        body = getattr(section, "page_content", None) or str(section)
        metadata = dict(getattr(section, "metadata", {}) or {})
        heading = _heading_trail(metadata)
        pieces = recursive.split_text(body) if len(body) > chunk_size else [body]
        for piece in pieces:
            piece = piece.strip()
            if not piece:
                continue
            start = text.find(piece, cursor)
            if start < 0:
                start = text.find(piece)
            if start < 0:
                start = min(cursor, len(text))
            end = min(len(text), start + len(piece))
            cursor = max(cursor, end)
            enriched = {k: v for k, v in metadata.items() if v}
            enriched["start_offset"] = start
            enriched["end_offset"] = end
            chunks.append(
                Chunk(
                    index=len(chunks),
                    text=piece,
                    heading=heading,
                    tokens=estimate_tokens(piece),
                    metadata=enriched,
                    start=start,
                    end=end,
                )
            )

    if not chunks and text:
        for piece in recursive.split_text(text):
            piece = piece.strip()
            if not piece:
                continue
            start = text.find(piece, cursor)
            if start < 0:
                start = text.find(piece)
            if start < 0:
                start = 0
            end = min(len(text), start + len(piece))
            cursor = max(cursor, end)
            chunks.append(
                Chunk(
                    index=len(chunks),
                    text=piece,
                    tokens=estimate_tokens(piece),
                    metadata={"start_offset": start, "end_offset": end},
                    start=start,
                    end=end,
                )
            )
    return chunks


def split_text(text: str, *, chunk_size: int = 1000, chunk_overlap: int = 150) -> list[Chunk]:
    """Plain-text splitter for non-markdown sources."""
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
    )
    return [
        Chunk(index=i, text=piece.strip(), tokens=estimate_tokens(piece))
        for i, piece in enumerate(splitter.split_text(text or ""))
        if piece.strip()
    ]


# ---------------------------------------------------------------------------
# Hierarchical (structure-aware) chunking
# ---------------------------------------------------------------------------
@dataclass
class _Line:
    text: str
    start: int
    end: int


@dataclass
class _Node:
    level: int
    title: str
    start: int
    end: int = 0
    lines: list[_Line] = field(default_factory=list)
    children: list[_Node] = field(default_factory=list)
    parent: _Node | None = None
    is_precept: bool = False
    unit: str = ""

    def trail_meta(self) -> dict[str, str]:
        titles: list[str] = []
        node: _Node | None = self
        while node is not None and node.level > 0:
            titles.append(node.title)
            node = node.parent
        titles.reverse()
        meta: dict[str, str] = {}
        for position, title in enumerate(titles[:4], start=1):
            meta[f"h{position}"] = title
        return meta

    def trail(self) -> str:
        return _heading_trail(self.trail_meta())


def _split_lines(markdown: str) -> list[_Line]:
    lines: list[_Line] = []
    offset = 0
    for raw in markdown.splitlines(keepends=True):
        text = raw.rstrip("\r\n")
        lines.append(_Line(text=text, start=offset, end=offset + len(text)))
        offset += len(raw)
    return lines


def _build_tree(lines: list[_Line]) -> _Node:
    root = _Node(level=0, title="", start=0, end=0)
    stack: list[_Node] = [root]
    for line in lines:
        match = _HEADING_RE.match(line.text)
        if match:
            level = len(match.group(1))
            title = match.group(2).strip()
            node = _Node(level=level, title=title, start=line.start, parent=None)
            while stack and stack[-1].level >= level:
                stack.pop()
            parent = stack[-1] if stack else root
            node.parent = parent
            parent.children.append(node)
            node.unit = precept_label(title)
            node.is_precept = bool(node.unit)
            stack.append(node)
        else:
            # A plain-text precept line closes an open precept heading so the
            # new precept becomes a sibling under the structural section.
            if stack[-1].is_precept and precept_label(line.text):
                stack.pop()
            stack[-1].lines.append(line)
    _compute_end(root)
    return root


def _compute_end(node: _Node) -> int:
    end = node.start
    if node.lines:
        end = max(end, max(line.end for line in node.lines))
    for child in node.children:
        end = max(end, _compute_end(child))
    node.end = end
    return end


def split_hierarchical(
    markdown: str,
    *,
    chunk_size: int = 1000,
    chunk_overlap: int = 150,
) -> Hierarchy:
    """Split markdown into document → section → precept/chunk leaves + parents."""
    text = (markdown or "").strip()
    if not text:
        return Hierarchy()
    # Offsets are computed against a markdown string with the same leading
    # whitespace shape callers hold; keep the original when it starts cleanly.
    source = markdown if markdown.strip() == text and not markdown[0].isspace() else text
    lines = _split_lines(source)
    root = _build_tree(lines)

    hierarchy = Hierarchy()
    parent_by_node: dict[int, Chunk] = {}

    def ensure_parent(node: _Node) -> Chunk:
        """Register (once) the section parent for ``node``."""
        key = str(len(hierarchy.parents))
        parent = Chunk(
            index=len(hierarchy.parents),
            text=source[node.start : node.end].strip(),
            heading=node.trail() or node.title,
            tokens=estimate_tokens(source[node.start : node.end]),
            metadata={**node.trail_meta(), "level": "section", "parent_key": key},
            level="section",
            key=key,
            start=node.start,
            end=node.end,
        )
        hierarchy.parents.append(parent)
        parent_by_node[id(node)] = parent
        return parent

    def add_leaf(
        title: str,
        heading: str,
        meta: dict[str, Any],
        start: int,
        end: int,
        *,
        unit: str = "",
        level: str = "chunk",
        parent: Chunk | None = None,
    ) -> None:
        start, end = _trim_range(source, start, end)
        if end <= start:
            return
        body = source[start:end]
        pieces = (
            _recursive_pieces(body, chunk_size, chunk_overlap)
            if len(body) > chunk_size
            else [body]
        )
        cursor = start
        for piece in pieces:
            piece = piece.strip()
            if not piece:
                continue
            piece_start = source.find(piece, cursor, end)
            if piece_start < 0:
                piece_start = source.find(piece, start, end)
            if piece_start < 0:
                piece_start = cursor
            piece_end = min(end, piece_start + len(piece))
            cursor = max(cursor, piece_end)
            leaf_meta = dict(meta)
            leaf_meta["start_offset"] = piece_start
            leaf_meta["end_offset"] = piece_end
            leaf_meta["level"] = level
            if unit:
                leaf_meta["unit"] = unit
            if parent is not None:
                leaf_meta["parent_key"] = parent.key
            hierarchy.units.append(
                Chunk(
                    index=len(hierarchy.units),
                    text=piece,
                    heading=heading,
                    tokens=estimate_tokens(piece),
                    metadata=leaf_meta,
                    unit=unit,
                    level=level,
                    parent_key=parent.key if parent is not None else "",
                    start=piece_start,
                    end=piece_end,
                )
            )

    def own_segments(node: _Node) -> list[tuple[int, int, str]]:
        """Split a node's direct lines on plain-text precept markers."""
        segments: list[tuple[int, int, str]] = []
        if not node.lines:
            return segments
        current_start = node.lines[0].start
        current_unit = ""
        has_content = False
        for line in node.lines:
            label = precept_label(line.text)
            if label:
                if has_content and line.start > current_start:
                    segments.append((current_start, line.start, current_unit))
                current_start = line.start
                current_unit = label
                has_content = True
            elif line.text.strip():
                has_content = True
        if has_content:
            segments.append((current_start, node.lines[-1].end, current_unit))
        return segments

    def structure_parent(node: _Node) -> Chunk:
        """Closest non-precept ancestor section (or the node itself if root-ish)."""
        candidate = node
        while candidate is not None and candidate.is_precept:
            candidate = candidate.parent
        if candidate is None:
            candidate = root
        if id(candidate) in parent_by_node:
            return parent_by_node[id(candidate)]
        # Prefer a real heading section; fall back to the node itself.
        if candidate is root and not root.children and not node.is_precept:
            target = node
        else:
            target = candidate
        return ensure_parent(target)

    def visit(node: _Node) -> None:
        meta = node.trail_meta()
        heading = node.trail()
        if node.is_precept:
            parent = structure_parent(node)
            add_leaf(
                node.title,
                heading,
                meta,
                node.start,
                node.end,
                unit=node.unit,
                level="precept",
                parent=parent,
            )
            return

        # Structural node: plain-text precepts inside its direct content lines.
        segments = own_segments(node)
        plain_precepts = [segment for segment in segments if segment[2]]
        if plain_precepts:
            parent = ensure_parent(node)
            for start, end, unit in segments:
                add_leaf(
                    node.title,
                    heading,
                    meta,
                    start,
                    end,
                    unit=unit,
                    level="precept" if unit else "chunk",
                    parent=parent,
                )
        for child in node.children:
            visit(child)

        # Direct content that is not split into precepts becomes plain leaves
        # (covers heading sections with children that also carry own text).
        if not plain_precepts:
            content_lines = [line for line in node.lines if line.text.strip()]
            if content_lines:
                parent = ensure_parent(node)
                add_leaf(
                    node.title,
                    heading or node.title,
                    meta,
                    content_lines[0].start,
                    content_lines[-1].end,
                    parent=parent,
                )

    visit(root)

    # Root-level structure for heading-less documents: if the root had direct
    # content with no precept markers and no heading children, ensure a parent.
    hierarchy.units.sort(key=lambda unit: (unit.start, unit.end))
    for position, unit in enumerate(hierarchy.units):
        unit.index = position

    if hierarchy.units and not hierarchy.parents:
        root.text = source.strip()
        root.end = len(source)
        parent = ensure_parent(root)
        for unit in hierarchy.units:
            unit.parent_key = parent.key
            unit.metadata["parent_key"] = parent.key

    return hierarchy
