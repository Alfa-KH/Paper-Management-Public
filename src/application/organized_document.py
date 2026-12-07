"""Versioned reading layout, retaining source block identities and exclusions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.application.bilingual_document import (
    BEGIN,
    END,
    Block,
    InvalidTranslation,
    _unit,
    parse_body,
    render_body,
)
from src.application.translation_layout import figure_labels

FORMAT_VERSION = 2
ABSTRACT_LABELS = {
    "objectives",
    "objective",
    "background",
    "purpose",
    "aim",
    "aims",
    "methods",
    "method",
    "results",
    "conclusion",
    "conclusions",
    "classification of evidence",
    "interpretation",
    "findings",
    "importance",
    "design",
    "setting",
    "participants",
    "main outcomes and measures",
    "meaning",
    "conclusions and relevance",
}
OTHER = {
    "glossary": "用語集",
    "abbreviations": "用語集",
    "author contributions": "著者貢献",
    "authors' contributions": "著者貢献",
    "study funding": "資金提供",
    "funding": "資金提供",
    "disclosure": "利益相反",
    "disclosures": "利益相反",
    "conflict of interest": "利益相反",
    "conflicts of interest": "利益相反",
    "references": "参考文献",
    "bibliography": "参考文献",
    "acknowledgments": "謝辞",
    "acknowledgements": "謝辞",
}
EXCLUDED_HEADINGS = {"correspondence", "more online", "related article", "editorial"}
BOILERPLATE = re.compile(
    r"^(?:\*?These authors equally contributed|From the .*(?:Center|Department)|"
    r"Go to .+ for full disclosures\.|The Article Processing Charge|"
    r"This is an open access article distributed|Correspondence\b|"
    r"(?:Prof\.|Dr\.) .+@|Received .+Accepted |FULL-LENGTH ARTICLE$|NPub\.org/|Page \d+$)",
    re.I | re.S,
)


def heading(block: Block) -> str:
    return re.sub(r"^#{1,6}\s+", "", block.source).strip().lower()


def normalized(text: str) -> str:
    return re.sub(r"[^\w]", "", text).lower()


@dataclass
class OrganizedDocument:
    title: Block
    authors: str
    journal: str
    abstract: Block | None = None
    body: list[Block] = field(default_factory=list)
    other: dict[str, list[Block]] = field(default_factory=dict)
    source_segments: dict = field(default_factory=dict)
    exclusions: list[dict] = field(default_factory=list)
    corrections: list[dict] = field(default_factory=list)

    @property
    def blocks(self) -> list[Block]:
        return (
            [self.title]
            + ([self.abstract] if self.abstract else [])
            + self.body
            + [b for group in self.other.values() for b in group]
        )

    def summary_sources(self) -> list[dict]:
        # The independent summary is based on the full article, not the publisher's digest.
        sources = [{"id": b.id, "text": b.source} for b in self.body if b.units]
        for block in self.body:
            for bid, text in self.source_segments.get(block.id, []):
                if bid != block.id:
                    sources.append({"id": bid, "text": text})
        return sources


def organize(
    body: str, metadata: dict, layout: dict | None = None
) -> OrganizedDocument:
    blocks = parse_body(body)
    title_text = metadata.get("title", "").strip()
    title_block = (
        next(
            (b for b in blocks if normalized(heading(b)) == normalized(title_text)),
            None,
        )
        if title_text
        else None
    )
    if title_block is None:
        title_text = title_text or "Untitled paper"
        title_block = Block(
            "title-v2", "# " + title_text, "heading", [_unit("title-v2", title_text)]
        )
    authors = "; ".join(
        ", ".join(str(a.get(k, "")) for k in ("family", "given") if a.get(k))
        if isinstance(a, dict)
        else str(a)
        for a in metadata.get("authors", []) or []
    )
    journal = " · ".join(
        str(metadata[k])
        for k in ("journal", "year", "volume", "issue", "pages")
        if metadata.get(k)
    )
    if metadata.get("doi"):
        journal += " · DOI: " + str(metadata["doi"])
    doc = OrganizedDocument(title_block, authors, journal.strip(" ·"))
    abstract_start = next(
        (i for i, b in enumerate(blocks) if re.match(r"^abstract\b", heading(b))), None
    )
    abstract_ids = set()
    if abstract_start is not None:
        selected = []
        seen_labels = set()
        for b in blocks[abstract_start:]:
            h = heading(b)
            if b is not blocks[abstract_start] and (
                BOILERPLATE.match(b.source)
                or (b.source.startswith("#") and h not in ABSTRACT_LABELS)
                or (b.source.startswith("#") and h in seen_labels)
                or b.kind in ("table", "source")
            ):
                break
            selected.append(b)
            if b.source.startswith("#"):
                seen_labels.add(h)
        source = "\n\n".join(re.sub(r"^#{1,6}\s*", "", b.source) for b in selected)
        # One request unit: never split Objectives/Methods/Results into separate translations.
        bid = selected[0].id
        doc.abstract = Block(bid, source, "abstract", [_unit("abstract-v2", source)])
        doc.source_segments[bid] = [(b.id, b.source) for b in selected]
        abstract_ids = {b.id for b in selected}
    elif metadata.get("abstract"):
        source = str(metadata["abstract"])
        doc.abstract = Block(
            "abstract-v2", source, "abstract", [_unit("abstract-v2", source)]
        )

    # Front matter from the PDF is displayed verbatim, never sent for translation.
    front_ids = set()
    if abstract_start is not None:
        front = blocks[:abstract_start]
        if title_block in front:
            after_title = front[front.index(title_block) + 1 :]
            if (
                after_title
                and after_title[0].kind == "paragraph"
                and (
                    re.search(r"\b(?:PhD|MD|MSc|Ph\.D\.)\b", after_title[0].source)
                    or sum(
                        str(a.get("family", "")) in after_title[0].source
                        for a in metadata.get("authors", []) or []
                        if isinstance(a, dict) and a.get("family")
                    )
                    >= 2
                    or (
                        authors
                        and normalized(after_title[0].source) == normalized(authors)
                    )
                )
            ):
                doc.authors = after_title[0].source
                front_ids.add(after_title[0].id)
            if len(after_title) > 1 and re.search(
                r"doi[:\s]|\b\d{4};", after_title[1].source, re.I
            ):
                doc.journal = after_title[1].source
                front_ids.add(after_title[1].id)

    skip_group = False
    other_group = ""
    short_article = False
    short_front = 0
    glossary_remaining = 0
    for b in blocks:
        if b is title_block or b.id in front_ids or b.id in abstract_ids:
            continue
        h = heading(b)
        is_heading = b.source.startswith("#")
        if is_heading:
            skip_group = h in EXCLUDED_HEADINGS
            if normalized(h) == normalized(heading(title_block)):
                short_article = True
                short_front = 2
            if short_article:
                other_group = "雑誌掲載の短縮版"
            elif h in OTHER:
                other_group = OTHER[h]
                glossary_remaining = 1 if other_group == "用語集" else 0
            elif not skip_group:
                other_group = ""
        if skip_group or BOILERPLATE.match(b.source):
            doc.exclusions.append({"id": b.id, "reason": "publication_boilerplate"})
            continue
        if abstract_start is not None and blocks.index(b) < abstract_start:
            # Preserve ambiguous front-page prose rather than treating it as
            # author metadata or silently discarding it.
            doc.other.setdefault("未分類（要確認）", []).append(b)
            continue
        # Repeated bibliographic information in the publisher's short article is also verbatim.
        if short_article and short_front and not is_heading:
            b = Block(b.id, b.source, "source")
            short_front -= 1
        if other_group:
            doc.other.setdefault(other_group, []).append(b)
            if not is_heading and glossary_remaining:
                glossary_remaining -= 1
                if not glossary_remaining:
                    other_group = ""
        else:
            doc.body.append(b)

    clean_figure_labels(doc, layout or {})
    title_block.source = "# " + re.sub(r"^#{1,6}\s*", "", title_block.source)
    return doc


def clean_figure_labels(doc: OrganizedDocument, layout: dict) -> None:
    labels = figure_labels(layout)
    if not labels:
        return
    # Match an entire Docling item, then remove only the positioned character
    # span. A word match alone is insufficient (e.g. dose in real prose).
    blocks = doc.body
    removed = set()
    for i, block in enumerate(blocks):
        if block.kind != "paragraph":
            continue
        matching = [x for x in labels if x["item_text"] == block.source]
        if not matching:
            continue
        # Isolated short text additionally needs an image in its reading-order
        # neighborhood; duplicates elsewhere are left for manual review.
        nearby = blocks[max(0, i - 4) : i + 4]
        if len(block.source) <= 32 and not any(
            b.source.startswith("![") for b in nearby
        ):
            continue
        clean = block.source
        spans = {tuple(x["charspan"]) for x in matching}
        for start, end in sorted(spans, reverse=True):
            clean = clean[:start] + clean[end:]
        clean = clean.strip()
        if not clean:
            removed.add(block.id)
            doc.exclusions.append(
                {"id": block.id, "reason": "figure_axis_label", "evidence": matching}
            )
            continue
        doc.corrections.append(
            {"id": block.id, "reason": "figure_label_span", "evidence": matching}
        )
        block.source = clean
        # Rejoin only a clearly unfinished sentence across a figure, followed by
        # its parenthesized continuation. Leave other ambiguous joins untouched.
        continuation = next(
            (
                b
                for b in blocks[i + 1 : i + 9]
                if b.kind == "paragraph" and b.source.startswith("(normalized ")
            ),
            None,
        )
        if (
            continuation
            and not clean.endswith((".", "!", "?"))
            and any(
                b.source.startswith("![")
                for b in blocks[i + 1 : blocks.index(continuation)]
            )
        ):
            doc.source_segments[block.id] = [
                (block.id, clean),
                (continuation.id, continuation.source),
            ]
            block.source += " " + continuation.source
            removed.add(continuation.id)
            doc.corrections.append(
                {
                    "id": block.id,
                    "merged": continuation.id,
                    "reason": "page_continuation",
                }
            )
        block.units = [_unit(block.id + "-v2", block.source)]
    doc.body = [b for b in blocks if b.id not in removed]


def validate_summary(result: dict, sources: list[dict]) -> None:
    valid_ids = {s["id"] for s in sources}
    for key in ("purpose", "methods", "results", "limitations"):
        claims = result.get(key)
        if not isinstance(claims, list) or not claims:
            raise InvalidTranslation("missing_summary_section")
        for claim in claims:
            if (
                not claim.get("source_blocks")
                or not set(claim["source_blocks"]) <= valid_ids
            ):
                raise InvalidTranslation("invalid_summary_source")
            text = claim.get("text", "")
            if not text.strip() or any(
                x in text for x in ("[[", "](", "http", "<!--", "\n#", "[!")
            ):
                raise InvalidTranslation("invalid_summary_text")
    size = sum(len(c["text"]) for section in result.values() for c in section)
    if not 600 <= size <= 1000:
        raise InvalidTranslation("summary_length")


def fold(label: str, text: str, kind: str = "note") -> str:
    return f"> [!{kind}]- {label}\n" + "\n".join(
        "> " + line if line else ">" for line in text.splitlines()
    )


def render_organized(
    doc: OrganizedDocument, translations: dict, summary: dict, extras: str = ""
) -> str:
    def render(blocks):
        return render_body(
            blocks, translations, wrapper=False, source_segments=doc.source_segments
        )

    parts = [
        BEGIN,
        render([doc.title]),
        "**著者**：" + (doc.authors or "記載なし"),
        "**雑誌・出版情報**：" + (doc.journal or "記載なし"),
    ]
    if extras.strip():
        parts.append(extras.strip())
    claims = []
    for key, label in (
        ("purpose", "目的"),
        ("methods", "方法"),
        ("results", "主要結果"),
        ("limitations", "限界"),
    ):
        claims.append("**" + label + "**")
        for c in summary[key]:
            links = " ".join(f"[[#^tr-{bid}|出典]]" for bid in c["source_blocks"])
            claims.append(c["text"] + " " + links)
    parts.append(fold("AI生成要約", "\n\n".join(claims), "summary"))
    parts.append("## Abstract")
    parts.append(
        render([doc.abstract]) if doc.abstract else "原文にAbstractが見つかりません。"
    )
    parts.extend(["## 本文", render(doc.body)])
    if doc.other:
        parts.append("## その他")
        for name, blocks in doc.other.items():
            parts.append(fold(name, render(blocks)))
    parts.append(END)
    return "\n\n".join(parts)
