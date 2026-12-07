"""Durable, single-worker translation jobs; source notes are changed only at commit."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path

import frontmatter
from filelock import FileLock, Timeout

from src.adapters.openai_translation import OpenAITranslator, TranslationFailure
from src.application.bilingual_document import (
    BEGIN,
    END,
    InvalidTranslation,
    locate_legacy_body,
    parse_body,
    render_body,
)
from src.application.organized_document import (
    FORMAT_VERSION,
    organize,
    render_organized,
    validate_summary,
)
from src.application.translation_layout import read_layout
from src.application.translation_review import apply_source_reviews, mask_reviewed_text

REASONS = {
    "missing_api_key": "APIキー未設定。PCの .env に設定して再実行してください。",
    "authentication_failed": "API認証を確認して再実行してください。",
    "insufficient_quota": "API利用残高を確認して再実行してください。",
    "conflict": "ノートが編集されています。元のノートを維持しました。",
    "missing_note": "元の論文ノートが見つかりません。",
    "rate_limit": "API利用制限。時間をおいて再実行してください。",
    "connection_failed": "API通信に失敗しました。",
    "request_timeout": "API応答が時間内に届きませんでした。再実行で続きから再開できます。",
    "api_unavailable": "APIが利用できません。",
    "api_request_rejected": "APIリクエストを確認してください。",
    "invalid_translation": "翻訳結果の検証に失敗しました。原文を維持しました。",
    "incomplete_response": "APIの応答が未完了でした。",
    "internal_error": "処理を完了できませんでした。元のノートを確認してください。",
    "translation_required": "既存の翻訳を完了してから再生成してください。",
}


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def now() -> str:
    return datetime.now(UTC).isoformat()


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".translation-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


class TranslationService:
    def __init__(
        self,
        library_root: Path,
        model: str = "gpt-6.2-sol",
        *,
        translator=None,
        on_progress=None,
    ):
        self.library_root = library_root.resolve()
        self.root = self.library_root.parent / ".translations"
        self.model = model
        self.on_progress = on_progress or (lambda message: None)
        self.translator = translator or OpenAITranslator(
            model, on_progress=self.on_progress
        )
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._mutex = threading.RLock()

    def _job_path(self, job_id: str) -> Path:
        if len(job_id) != 64 or any(c not in "0123456789abcdef" for c in job_id):
            raise ValueError("Invalid job id")
        return self.root / job_id / "job.json"

    def _read(self, job_id: str) -> dict:
        return json.loads(self._job_path(job_id).read_text(encoding="utf-8"))

    def _save(self, job: dict) -> None:
        job["updated_at"] = now()
        with self._mutex:
            atomic_write(
                self._job_path(job["id"]), json.dumps(job, ensure_ascii=False, indent=2)
            )

    def _note(self, relative: str) -> Path:
        path = (self.library_root / relative).resolve()
        if not path.is_relative_to(self.library_root) or path.suffix != ".md":
            raise ValueError("Note must be inside the library")
        return path

    def enqueue(
        self,
        note_path: Path,
        paper_id: str,
        start: int | None = None,
        end: int | None = None,
    ) -> str:
        note_path = note_path.resolve()
        relative = str(note_path.relative_to(self.library_root))
        original = note_path.read_text(encoding="utf-8")
        if start is None or end is None:
            start, end = locate_legacy_body(original)
        if not (0 <= start < end <= len(original)) or BEGIN in original[start:end]:
            raise InvalidTranslation("invalid_source_range")
        source = original[start:end]
        job_id = digest(relative + "\0" + paper_id + "\0" + source)
        self.root.mkdir(parents=True, exist_ok=True)
        with self._mutex, FileLock(str(self.root / "enqueue.lock")):
            if not self._job_path(job_id).exists():
                atomic_write(self._job_path(job_id).parent / "original.md", original)
                job = {
                    "id": job_id,
                    "note": relative,
                    "paper_id": paper_id,
                    "source_hash": digest(original),
                    "start": start,
                    "end": end,
                    "status": "pending",
                    "reason": "",
                    "created_at": now(),
                    "model": self.model,
                    "translations": {},
                    "glossary": [],
                    "usage": [],
                    "format_version": FORMAT_VERSION,
                    "provenance": read_layout(note_path),
                }
                self._save(job)
        self._wake.set()
        self.write_status()
        return job_id

    def jobs(self) -> list[dict]:
        if not self.root.exists():
            return []
        with self._mutex:
            return [
                json.loads(p.read_text(encoding="utf-8"))
                for p in sorted(self.root.glob("*/job.json"))
            ]

    def write_status(self) -> None:
        lines = [
            "# 翻訳状況",
            "",
            "APIキーやAPIの応答本文は、このノートに記録しません。",
            "",
        ]
        labels = {
            "pending": "待機",
            "running": "翻訳中",
            "complete": "完了",
            "blocked": "保留",
            "conflict": "要確認",
        }
        for job in self.jobs():
            inputs = sum(u["input_tokens"] for u in job["usage"])
            outputs = sum(u["output_tokens"] for u in job["usage"])
            note = self._note(job["note"])
            lines.extend(
                [
                    f"## {note.stem}",
                    "",
                    f"- 状態: {labels.get(job['status'], job['status'])}",
                    f"- モデル: {job['model']}",
                    f"- 更新日時（UTC）: {job['updated_at']}",
                    f"- トークン: 入力 {inputs} / 出力 {outputs}",
                    f"- ジョブID: `{job['id']}`",
                ]
            )
            if job.get("reason"):
                lines.append(
                    "- " + REASONS.get(job["reason"], REASONS["internal_error"])
                )
            lines.append("")
        with self._mutex:
            atomic_write(self.library_root.parent / "翻訳状況.md", "\n".join(lines))

    def _check_note(self, job: dict, original: str) -> Path:
        note = self._note(job["note"])
        if not note.exists():
            raise TranslationFailure("missing_note")
        if note.read_text(encoding="utf-8") != original:
            raise TranslationFailure("conflict")
        return note

    def _ensure_layout(self, job: dict) -> None:
        if job.get("provenance"):
            return
        note = self._note(job["note"])
        job["provenance"] = read_layout(note)
        if not job["provenance"] and note.with_suffix(".pdf").exists():
            from src.application.pdf_content_extractor import extract_pdf_content
            from src.application.translation_layout import save_layout

            self.on_progress("PDFの図・本文の位置情報を確認しています…")
            extraction = extract_pdf_content(str(note.with_suffix(".pdf")))
            if extraction.provenance:
                save_layout(note, extraction.provenance, note.with_suffix(".pdf"))
                job["provenance"] = read_layout(note)

    def run(self, job_id: str, *, retry: bool = False) -> dict:
        """Worker lock excludes CLI/background overlap, including across processes."""
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            with FileLock(str(self.root / "worker.lock"), timeout=0):
                return self._run_locked(job_id, retry=retry)
        except Timeout:
            self.on_progress(
                "別の翻訳処理が実行中です。完了を待ってから再実行してください。"
            )
            return self._read(job_id)

    def revise(self, job_id: str) -> dict:
        """Create one durable revision, preserving source and pre-update snapshots."""
        with FileLock(str(self.root / "worker.lock"), timeout=0):
            old = self._read(job_id)
            if old.get("format_version", 1) >= FORMAT_VERSION:
                return self._run_locked(job_id, retry=True)
            revision_id = digest(job_id + f"\0format-{FORMAT_VERSION}")
            if self._job_path(revision_id).exists():
                return self._run_locked(revision_id, retry=True)
            if old["status"] != "complete":
                raise TranslationFailure("translation_required")
            note = self._note(old["note"])
            before = note.read_text(encoding="utf-8")
            original = (self._job_path(job_id).parent / "original.md").read_text(
                encoding="utf-8"
            )
            # Compare the generated region only: user notes appended outside it are allowed.
            expected = render_body(
                parse_body(original[old["start"] : old["end"]]), old["translations"]
            )
            if before.count(BEGIN) != 1 or before.count(END) != 1:
                raise TranslationFailure("conflict")
            begin, end = before.index(BEGIN), before.index(END) + len(END)
            if before[begin:end] != expected:
                raise TranslationFailure("conflict")
            target = self._job_path(revision_id).parent
            atomic_write(target / "original.md", original)
            atomic_write(target / "before.md", before)
            job = copy.deepcopy(old)
            job.update(
                id=revision_id,
                parent_job=job_id,
                format_version=FORMAT_VERSION,
                created_at=now(),
                status="pending",
                reason="",
                usage=[],
                before_hash=digest(before),
                replace_start=begin,
                replace_end=end,
                provenance=read_layout(note),
            )
            for key in ("output_hash", "wiki_preview", "review_candidates", "summary"):
                job.pop(key, None)
            self._ensure_layout(job)
            doc = organize(
                original[old["start"] : old["end"]],
                frontmatter.loads(original).metadata,
                job["provenance"],
            )
            old_units = {
                u.id: u.source
                for b in parse_body(original[old["start"] : old["end"]])
                for u in b.units
            }
            job["translations"] = {
                u.id: old["translations"][u.id]
                for b in doc.blocks
                for u in b.units
                if old_units.get(u.id) == u.source and u.id in old["translations"]
            }
            self._save(job)
            return self._run_locked(revision_id, retry=True)

    def apply_review(self, job_id: str, reviews: list[dict], *, pdf_hash: str) -> dict:
        """Commit explicit PDF-checked changes as a separate resumable revision.

        Each item carries its source hash, PDF page(s), evidence, complete Japanese
        text and review decision. No automatic dismissal of warnings is permitted.
        """
        with FileLock(str(self.root / "worker.lock"), timeout=0):
            old = self._read(job_id)
            if old["status"] != "complete" or old.get("format_version", 1) < 2:
                raise TranslationFailure("translation_required")
            note = self._note(old["note"])
            if (
                hashlib.sha256(note.with_suffix(".pdf").read_bytes()).hexdigest()
                != pdf_hash
            ):
                raise TranslationFailure("conflict")
            review_id = digest(
                job_id
                + json.dumps(reviews, ensure_ascii=False, sort_keys=True)
                + pdf_hash
            )
            if self._job_path(review_id).exists():
                return self._run_locked(review_id, retry=True)
            before = note.read_text(encoding="utf-8")
            if before.count(BEGIN) != 1 or before.count(END) != 1:
                raise TranslationFailure("conflict")
            begin, end = before.index(BEGIN), before.index(END) + len(END)
            if digest(before[begin:end]) != old.get("managed_hash"):
                raise TranslationFailure("conflict")
            original = (self._job_path(job_id).parent / "original.md").read_text(
                encoding="utf-8"
            )
            doc = organize(
                original[old["start"] : old["end"]],
                frontmatter.loads(original).metadata,
                old.get("provenance", {}),
            )
            combined = old.get("pdf_reviews", []) + reviews
            apply_source_reviews(doc, combined)
            units = {u.id: u for b in doc.blocks for u in b.units}
            translations = copy.deepcopy(old["translations"])
            if len({r["id"] for r in reviews}) != len(reviews):
                raise InvalidTranslation("duplicate_review")
            for review in reviews:
                if (
                    not review.get("pages")
                    or not review.get("evidence")
                    or not isinstance(review.get("needs_review"), bool)
                ):
                    raise InvalidTranslation("missing_review_evidence")
                translations[review["id"]] = {
                    "id": review["id"],
                    "ja": mask_reviewed_text(units[review["id"]], review["ja"]),
                    "needs_review": review["needs_review"],
                    "review_message": review.get("review_message", ""),
                }
            # Fail validation before writing any revision files.
            render_organized(doc, translations, old["summary"])
            validate_summary(old["summary"], doc.summary_sources())
            job = copy.deepcopy(old)
            fm = re.match(r"\A---\n.*?\n---\n", original, re.S)
            extras = old.get("header_extras", original[fm.end() : old["start"]])
            job.update(
                id=review_id,
                parent_job=job_id,
                review_revision=True,
                created_at=now(),
                status="pending",
                reason="",
                usage=[],
                before_hash=digest(before),
                replace_start=begin,
                replace_end=end,
                translations=translations,
                pdf_reviews=combined,
                reviewed_pdf_hash=pdf_hash,
                header_extras=extras,
            )
            for key in ("output_hash", "managed_hash", "review_candidates"):
                job.pop(key, None)
            target = self._job_path(review_id).parent
            atomic_write(target / "original.md", original)
            atomic_write(target / "before.md", before)
            self._save(job)
            return self._run_locked(review_id, retry=True)

    def _run_locked(self, job_id: str, *, retry: bool) -> dict:
        job = self._read(job_id)
        if isinstance(self.translator, OpenAITranslator):
            self.translator.model = job["model"]
        if job["status"] == "complete" or (
            job["status"] in ("blocked", "conflict") and not retry
        ):
            return job
        original = (self._job_path(job_id).parent / "original.md").read_text(
            encoding="utf-8"
        )
        before = (
            (self._job_path(job_id).parent / "before.md").read_text(encoding="utf-8")
            if job.get("parent_job")
            else original
        )
        try:
            if digest(original) != job["source_hash"]:
                raise TranslationFailure("conflict")
            if job.get("before_hash") and digest(before) != job["before_hash"]:
                raise TranslationFailure("conflict")
            # Recover a crash after atomic note replacement but before saving status.
            note = self._note(job["note"])
            if (
                job.get("output_hash")
                and note.exists()
                and digest(note.read_text(encoding="utf-8")) == job["output_hash"]
            ):
                job["status"], job["reason"] = "complete", ""
                self._save(job)
                return job
            self._check_note(job, before)
            job["status"], job["reason"] = "running", ""
            self._save(job)
            blocks = parse_body(original[job["start"] : job["end"]])
            doc = None
            if job.get("format_version", 1) >= 2:
                if not job.get("review_revision"):
                    self._ensure_layout(job)
                doc = organize(
                    original[job["start"] : job["end"]],
                    frontmatter.loads(original).metadata,
                    job.get("provenance", {}),
                )
                apply_source_reviews(doc, job.get("pdf_reviews", []))
                blocks = doc.blocks
                job["exclusions"], job["corrections"] = doc.exclusions, doc.corrections
            units = [unit for block in blocks for unit in block.units]
            # A stricter earlier validator may have rejected a valid spelling change.
            # Revalidate stored API output locally before paying to translate it again.
            for unit in units:
                candidate = job.get("review_candidates", {}).get(unit.id)
                if candidate is not None and isinstance(
                    candidate.get("needs_review"), bool
                ):
                    try:
                        unit.restore(candidate["ja"])
                    except InvalidTranslation:
                        continue
                    job["translations"][unit.id] = candidate
                    job["review_candidates"].pop(unit.id)
            self._save(job)
            pending = [unit for unit in units if unit.id not in job["translations"]]
            self.on_progress(
                f"翻訳開始: {len(units)}項目中 {len(units) - len(pending)}項目が保存済みです。"
            )
            self.write_status()
            while pending:
                if self._stop.is_set():
                    job["status"] = "pending"
                    self._save(job)
                    return job
                self._check_note(job, before)
                batch, size = [], 0
                while pending and (
                    not batch
                    or (len(batch) < 16 and size + len(pending[0].text) <= 4000)
                ):
                    unit = pending.pop(0)
                    batch.append(unit)
                    size += len(unit.text)
                position = units.index(batch[0])
                context = "\n".join(
                    u.source for u in units[max(0, position - 2) : position]
                )[-2000:]
                self.on_progress(
                    f"APIに{len(batch)}項目を送信します。応答を待っています…"
                )
                result, usage = self.translator.translate(
                    [{"id": u.id, "text": u.text, "table_cell": u.cell} for u in batch],
                    job["glossary"],
                    context,
                )
                job["usage"].append({**usage, "at": now()})
                self._save(job)
                returned = result.get("units", [])
                if len(returned) != len(batch) or {u["id"] for u in returned} != {
                    u.id for u in batch
                }:
                    raise InvalidTranslation("unit_ids_changed")
                results = {u["id"]: u for u in returned}
                invalid = []
                for unit in batch:
                    try:
                        unit.restore(results[unit.id]["ja"])
                        if not isinstance(results[unit.id].get("needs_review"), bool):
                            raise InvalidTranslation("missing_review_flag")
                    except InvalidTranslation as exc:
                        invalid.append({"id": unit.id, "reason": str(exc)})
                        job.setdefault("review_candidates", {})[unit.id] = results[
                            unit.id
                        ]
                    else:
                        job["translations"][unit.id] = results[unit.id]
                        job.setdefault("review_candidates", {}).pop(unit.id, None)
                job["validation_details"] = invalid
                self._save(job)
                if invalid:
                    self.on_progress(
                        f"{len(invalid)}項目の照合が必要です。検証済みの{len(job['translations'])}項目を保存しました。"
                    )
                    raise InvalidTranslation("invalid_unit")
                glossary = {t["en"]: t for t in job["glossary"]}
                for term in result.get("glossary", []):
                    glossary.setdefault(term["en"], term)
                job["glossary"] = list(glossary.values())
                self._save(job)
                self.write_status()
                self.on_progress(
                    f"翻訳保存: {len(job['translations'])}/{len(units)}項目"
                )
            if doc is not None:
                sources = doc.summary_sources()
                if not job.get("summary"):
                    self._check_note(job, before)
                    self.on_progress("本文を根拠に日本語要約を生成しています…")
                    summary, usage = self.translator.summarize(sources)
                    job["usage"].append({**usage, "at": now(), "purpose": "summary"})
                    # Cache the response before validation, including for safe local review.
                    job["summary_candidate"] = summary
                    self._save(job)
                    validate_summary(summary, sources)
                    job["summary"] = summary
                    self._save(job)
                validate_summary(job["summary"], sources)
                fm = re.match(r"\A---\n.*?\n---\n", before, re.S)
                if not fm:
                    raise InvalidTranslation("missing_frontmatter")
                start = job.get("replace_start", job["start"])
                end = job.get("replace_end", job["end"])
                extras = before[fm.end() : start]
                if job.get("review_revision"):
                    extras = job["header_extras"]
                # Remove only the known app-generated heading and separator. Preserve
                # PDF links and arbitrary user text before/after the managed region.
                titles = {
                    self._note(job["note"]).stem,
                    str(frontmatter.loads(original).get("title", "")),
                }
                extras = extras.rstrip()
                if extras.endswith("\n---"):
                    extras = extras[:-4]
                extras = "\n".join(
                    line
                    for line in extras.splitlines()
                    if not (line.startswith("# ") and line[2:] in titles)
                )
                job["header_extras"] = extras
                output = (
                    before[: fm.end()]
                    + "\n"
                    + render_organized(doc, job["translations"], job["summary"], extras)
                    + "\n\n"
                    + before[end:]
                )
                job["managed_hash"] = digest(
                    output[output.index(BEGIN) : output.index(END) + len(END)]
                )
            else:
                output = (
                    original[: job["start"]]
                    + render_body(blocks, job["translations"])
                    + "\n\n"
                    + original[job["end"] :]
                )
            job["output_hash"] = digest(output)
            self._save(job)
            note = self._check_note(job, before)
            atomic_write(note, output)
            self.on_progress("対訳ノートを保存しました。")
            job["status"], job["reason"] = "complete", ""
        except TranslationFailure as exc:
            job["status"] = "conflict" if exc.code == "conflict" else "blocked"
            job["reason"] = exc.code if exc.code in REASONS else "internal_error"
        except InvalidTranslation:
            job["status"], job["reason"] = "blocked", "invalid_translation"
        except Exception:
            # SDK/OS errors can contain request bodies; never log their text.
            job["status"], job["reason"] = "blocked", "internal_error"
        self._save(job)
        self.write_status()
        return job

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="paper-translation", daemon=True
        )
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                for job in self.jobs():
                    if self._stop.is_set():
                        break
                    if job["status"] in ("pending", "running"):
                        self.run(job["id"])
            except Exception:
                # Keep serving imports even when a drive is temporarily unavailable.
                pass
            self._wake.wait(5)
            self._wake.clear()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)
