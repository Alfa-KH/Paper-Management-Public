"""Deterministic Markdown assembly: the model never rewrites source text/assets."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

BEGIN = "<!-- paper-translation:begin -->"
END = "<!-- paper-translation:end -->"
TOKEN = re.compile(r"⟦P\d+⟧")
PROTECTED = re.compile(
    r"!?\[[^\]\n]*\]\([^\n]*?\)|!?\[\[[^\n]*?\]\]"
    r"|https?://[^\s<>]+|`[^`]+`|\$\$[\s\S]*?\$\$|\$[^$\n]+\$"
    r"|\[(?:\d+[ ,–\-]*)+\]|\[\^[^\]]+\]"
    r"|(?:[<>≤≥=±−+\-]\s*)?(?:\d+(?:[.,]\d+)*(?:[eE][+−\-]?\d+)?)(?:%)?"
    r"|(?<!\w)(?:mV|µV|μV|mA|µA|μA|Hz|kHz|MHz|ms|mmHg|mm|cm|mg|kg|mL|μs|µs|°C)(?!\w)"
)
HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
REFERENCES = re.compile(
    r"^(?:references|bibliography|literature cited|参考文献)\s*$", re.I
)
TABLE_RULE = re.compile(r"^\s*\|?[\s:|\-]+\|?\s*$")


def _numeric_check_text(source: str, translated: str) -> str:
    """Allow only source-backed month names and the grammatical 'per day'."""
    text = TOKEN.sub("", translated)
    for number, name in enumerate(
        (
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ),
        1,
    ):
        count = len(re.findall(rf"\b{name}\b", source))
        if count:
            text = re.sub(rf"(?<!\d){number}(?=月)", "", text, count=count)
    count = len(re.findall(r"\bper day\b", source, re.I))
    if count:
        text = re.sub(r"(?<!\d)1(?=日(?:当たり|あたり|につき))", "", text, count=count)
    return text


class InvalidTranslation(ValueError):
    """Only fixed, non-secret messages may be exposed to users."""


@dataclass
class Unit:
    id: str
    source: str
    text: str
    protected: list[str]
    cell: bool = False

    def restore(self, translated: str) -> str:
        if not isinstance(translated, str) or not translated.strip():
            raise InvalidTranslation("empty_translation")
        if Counter(TOKEN.findall(translated)) != Counter(TOKEN.findall(self.text)):
            raise InvalidTranslation("protected_values_changed")
        if self.cell and ("\n" in translated or re.search(r"(?<!\\)\|", translated)):
            raise InvalidTranslation("table_structure_changed")
        if BEGIN in translated or END in translated or "<!--" in translated:
            raise InvalidTranslation("unexpected_markup")
        # Links, images and math must only come from the protected source.
        if re.search(r"!?\[.*?\]\(|!?\[\[|https?://", translated):
            raise InvalidTranslation("unexpected_link")
        source_numbers = Counter(re.findall(r"\d+", TOKEN.sub("", self.text)))
        if (
            Counter(re.findall(r"\d+", _numeric_check_text(self.source, translated)))
            != source_numbers
        ):
            raise InvalidTranslation("unexpected_number")
        return TOKEN.sub(lambda m: self.protected[int(m[0][2:-1])], translated.strip())


@dataclass
class Block:
    id: str
    source: str
    kind: str
    units: list[Unit] = field(default_factory=list)
    # Tables retain their exact separators and nonlinguistic cells.
    table: list[list[str | Unit]] = field(default_factory=list)


def _unit(unit_id: str, text: str, cell: bool = False) -> Unit:
    protected: list[str] = []

    def replace(match: re.Match) -> str:
        protected.append(match[0])
        return f"⟦P{len(protected) - 1}⟧"

    masked = PROTECTED.sub(replace, text)
    return Unit(unit_id, text, masked, protected, cell)


def _has_text(text: str) -> bool:
    return bool(re.search(r"[A-Za-z\u3040-\u30ff\u4e00-\u9fff]", TOKEN.sub("", text)))


def _raw_blocks(body: str) -> list[str]:
    blocks, pending = [], []
    fence = ""
    for line in body.splitlines():
        stripped = line.strip()
        if fence:
            pending.append(line)
            if stripped.startswith(fence):
                blocks.append("\n".join(pending))
                pending, fence = [], ""
            continue
        if stripped.startswith(("```", "~~~")) or stripped == "$$":
            if pending:
                blocks.append("\n".join(pending))
            pending = [line]
            fence = stripped[:3] if stripped.startswith(("```", "~~~")) else "$$"
        elif not stripped:
            if pending:
                blocks.append("\n".join(pending))
                pending = []
        elif HEADING.fullmatch(line):
            if pending:
                blocks.append("\n".join(pending))
                pending = []
            blocks.append(line)
        else:
            pending.append(line)
    if pending:
        blocks.append("\n".join(pending))
    return blocks


def parse_body(body: str) -> list[Block]:
    """Preserve block order; translate table cells rather than table Markdown."""
    blocks: list[Block] = []
    reference_level = 0
    # Keep fenced code/display math intact even if it has blank lines.
    chunks = _raw_blocks(body)
    for raw in chunks:
        raw = raw.strip()
        if not raw:
            continue
        block_id = f"b{len(blocks) + 1:04d}"
        heading = HEADING.fullmatch(raw)
        if heading:
            if reference_level and len(heading[1]) <= reference_level:
                reference_level = 0
            if REFERENCES.fullmatch(heading[2]):
                reference_level = len(heading[1])
        block = Block(block_id, raw, "paragraph")
        if (
            reference_level
            or raw.startswith(("```", "~~~", "$$"))
            or raw in ("---", "***")
        ):
            block.kind = "source"
        elif heading:
            block.kind = "heading"
            block.units = [_unit(block_id, heading[2])]
        elif len(raw.splitlines()) > 1 and TABLE_RULE.fullmatch(raw.splitlines()[1]):
            block.kind = "table"
            for row_index, row in enumerate(raw.splitlines()):
                cells: list[str | Unit] = []
                # Escaped pipes remain inside their cell.
                for column, cell in enumerate(re.split(r"(?<!\\)\|", row)):
                    unit = _unit(f"{block_id}r{row_index}c{column}", cell, cell=True)
                    if (
                        row_index != 1
                        and _has_text(unit.text)
                        and cell.strip() not in {"M", "F", "R", "L"}
                    ):
                        cells.append(unit)
                        block.units.append(unit)
                    else:
                        cells.append(cell)
                block.table.append(cells)
        else:
            # Bound request size while keeping one English fold per paragraph.
            parts = re.findall(r"[\s\S]{1,4000}(?:\s+|$)|\S{1,4000}", raw)
            block.units = [
                _unit(f"{block_id}p{i}", part) for i, part in enumerate(parts)
            ]
            if not any(_has_text(u.text) for u in block.units):
                block.units = []
                block.kind = "source"
        blocks.append(block)
    return blocks


def render_body(
    blocks: list[Block],
    translations: dict,
    *,
    wrapper: bool = True,
    source_segments: dict | None = None,
) -> str:
    parts = (
        [
            BEGIN,
            "> [!info] 日本語対訳\n> 日本語はAIによる翻訳です。各段落の「英語原文」を開いて確認できます。",
        ]
        if wrapper
        else []
    )
    for block in blocks:
        if not block.units:
            parts.append(block.source + (f"\n\n^tr-{block.id}" if not wrapper else ""))
            continue
        values: dict[str, str] = {}
        review = False
        review_messages = []
        for unit in block.units:
            result = translations.get(unit.id)
            if not isinstance(result, dict) or not isinstance(
                result.get("needs_review"), bool
            ):
                raise InvalidTranslation("missing_translation")
            values[unit.id] = unit.restore(result.get("ja"))
            review |= result["needs_review"]
            if result["needs_review"] and result.get("review_message"):
                review_messages.append(result["review_message"])
        if block.kind == "heading":
            heading = HEADING.fullmatch(block.source)
            japanese = f"{heading[1]} {values[block.units[0].id]} / {heading[2]}"
        elif block.kind == "table":
            japanese = "\n".join(
                "|".join(values[c.id] if isinstance(c, Unit) else c for c in row)
                for row in block.table
            )
        else:
            japanese = "\n".join(values[u.id] for u in block.units)
        if review:
            message = (
                "\n".join(dict.fromkeys(review_messages))
                or "原文の抽出状態または訳語に確認が必要です。PDFと照合してください。"
            )
            japanese += "\n\n> [!warning] 要確認\n" + "\n".join(
                "> " + line for line in message.splitlines()
            )
        # Block IDs provide stable source links for the Wiki.
        japanese += f"\n\n^tr-{block.id}"
        if block.kind != "heading":
            segments = (source_segments or {}).get(block.id, [(block.id, block.source)])
            english = "\n\n".join(
                text + (f"\n\n^tr-{bid}" if bid != block.id else "")
                for bid, text in segments
            )
            japanese += "\n\n> [!quote]- 英語原文\n" + "\n".join(
                "> " + line if line else ">" for line in english.splitlines()
            )
        parts.append(japanese)
    if wrapper:
        parts.append(END)
    return "\n\n".join(parts)


def locate_legacy_body(note: str) -> tuple[int, int]:
    """Only accept the app's known legacy separator after frontmatter."""
    if BEGIN in note or END in note:
        raise InvalidTranslation("already_translated")
    match = re.match(r"\A---\n.*?\n---\n", note, re.S)
    if not match:
        raise InvalidTranslation("missing_frontmatter")
    separator = note.find("\n---\n\n", match.end())
    if separator < 0:
        raise InvalidTranslation("missing_extracted_body")
    start = separator + len("\n---\n\n")
    # Existing hand-written tail sections stay outside the generated region.
    tail = re.search(
        r"^## (?:Related Papers|Related Concepts|関連論文|関連概念|メモ|Notes)\s*$",
        note[start:],
        re.M,
    )
    end = start + tail.start() if tail else len(note)
    if not note[start:end].strip():
        raise InvalidTranslation("missing_extracted_body")
    return start, end
