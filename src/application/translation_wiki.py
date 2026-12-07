"""Small, source-linked Wiki preview, generated only on explicit CLI request."""

from __future__ import annotations

from pathlib import Path

import frontmatter

from src.adapters.openai_translation import TranslationFailure
from src.application.bilingual_document import parse_body
from src.application.translation_service import (
    TranslationService,
    atomic_write,
    digest,
    now,
)


def create_wiki_preview(service: TranslationService, job_id: str) -> Path:
    job = service._read(job_id)
    if job["status"] != "complete":
        raise TranslationFailure("translation_required")
    target = service.library_root.parent / "wiki" / "concepts" / "adaptive-dbs.md"
    if target.exists():
        # Never replace an existing concept or issue a second paid request for it.
        return target
    original = (service._job_path(job_id).parent / "original.md").read_text(
        encoding="utf-8"
    )
    blocks = [b for b in parse_body(original[job["start"] : job["end"]]) if b.units]
    if job.get("format_version", 1) >= 2:
        from src.application.organized_document import organize

        doc = organize(
            original[job["start"] : job["end"]],
            frontmatter.loads(original).metadata,
            job.get("provenance", {}),
        )
        from src.application.translation_review import apply_source_reviews

        apply_source_reviews(doc, job.get("pdf_reviews", []))
        blocks = [b for b in doc.body if b.units]
    valid_ids = {b.id for b in blocks}
    if not job.get("wiki_preview"):
        result, usage = service.translator.wiki(
            [{"id": b.id, "text": b.source} for b in blocks]
        )
        job["usage"].append({**usage, "at": now(), "purpose": "wiki"})
        service._save(job)
        for section in ("explanation", "findings", "limitations"):
            if not result.get(section):
                raise TranslationFailure("invalid_wiki")
            for claim in result[section]:
                if (
                    not claim["source_blocks"]
                    or not set(claim["source_blocks"]) <= valid_ids
                ):
                    raise TranslationFailure("invalid_wiki")
                if any(s in claim["text"] for s in ("[[", "](", "http", "<!--")):
                    raise TranslationFailure("invalid_wiki")
        job["wiki_preview"] = result
        service._save(job)
    result = job["wiki_preview"]
    note = service._note(job["note"])
    current = note.read_text(encoding="utf-8")
    if digest(current) != job["output_hash"]:
        raise TranslationFailure("conflict")
    note_link = "library/" + Path(job["note"]).with_suffix("").as_posix()
    lines = [
        "---",
        "name: 適応型深部脳刺激（adaptive DBS）",
        "description: 単一論文に基づく適応型DBSの概念見本",
        "type: concept",
        "status: stub",
        "---",
        "",
        "# 適応型深部脳刺激（adaptive DBS）",
        "",
        "> [!info] Wiki見本",
        "> 1本の論文に基づくAI生成の概念ノートです。分野全体の合意を示すものではありません。",
        "",
    ]
    for key, heading in (
        ("explanation", "概念"),
        ("findings", "この論文の知見"),
        ("limitations", "限界"),
    ):
        lines.extend([f"## {heading}", ""])
        for claim in result[key]:
            links = " ".join(
                f"[[{note_link}#^tr-{bid}|出典 {bid}]]"
                for bid in claim["source_blocks"]
            )
            lines.extend([claim["text"] + " " + links, ""])
    lines.extend(["## 英語用語", ""])
    lines.extend(f"- {t['en']}：{t['ja']}" for t in result["terms"])
    lines.extend(["", "## Related Papers", f"- [[{note_link}]]", ""])
    index = target.parent.parent / "index.md"
    index_before = index.read_text(encoding="utf-8") if index.exists() else "# Wiki\n"
    index_entry = "- [[concepts/adaptive-dbs|適応型深部脳刺激（adaptive DBS）]] — stub"
    backlink = "[[wiki/concepts/adaptive-dbs|適応型深部脳刺激（adaptive DBS）]]"
    # All content is ready before any note is changed; preserve existing index prose.
    if note.read_text(encoding="utf-8") != current:
        raise TranslationFailure("conflict")
    if backlink not in current:
        updated = current.rstrip() + "\n\n## Related Concepts\n\n- " + backlink + "\n"
        atomic_write(note, updated)
        job["output_hash"] = digest(updated)
        service._save(job)
    if "concepts/adaptive-dbs" not in index_before:
        atomic_write(index, index_before.rstrip() + "\n\n" + index_entry + "\n")
    atomic_write(target, "\n".join(lines))
    service.write_status()
    return target
