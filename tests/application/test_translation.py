from __future__ import annotations

import pytest

from src.adapters.openai_translation import TranslationFailure
from src.application.bilingual_document import (
    BEGIN,
    TOKEN,
    InvalidTranslation,
    locate_legacy_body,
    parse_body,
)
from src.application.translation_service import TranslationService
from src.application.translation_wiki import create_wiki_preview
from src.config.translation import TranslationSettings, load_local_environment

BODY = """## Methods

We studied 6 patients at 130 Hz (p < 0.001). See [1] and $x=2$.

![Figure 1](paper.assets/figure-1.png)

Figure 1. Stimulation settings at 2 mA.

| Case | Age, y | Response |
| --- | --- | --- |
| 1 | 59 | Improved |
| 2 | 62 | Unchanged |

## References

1. Smith et al. Original title. 2018.
"""
HEADER = '---\npaper_id: "10.123/test"\ntitle: Test\nmemo: 手書きメモ\n---\n\n# Test\n\n[PDF](paper.pdf)\n\n---\n\n'
TAIL = "\n\n## Related Papers\n\n[[Other]]\n\n## メモ\n\n自分の記録\n"


class FakeTranslator:
    def __init__(self):
        self.calls = 0
        self.wiki_calls = 0
        self.fail_on = None
        self.edit = None
        self.model = "test-model"

    def translate(self, units, glossary, context):
        self.calls += 1
        if self.edit:
            self.edit()
        if self.calls == self.fail_on:
            raise TranslationFailure("connection_failed")
        return {
            "units": [
                {
                    "id": u["id"],
                    "ja": "日本語 " + " ".join(TOKEN.findall(u["text"])),
                    "needs_review": False,
                }
                for u in units
            ],
            "glossary": [{"en": "stimulation", "ja": "刺激"}],
        }, {"model": self.model, "input_tokens": 100, "output_tokens": 50}

    def wiki(self, blocks):
        self.wiki_calls += 1
        claim = {"text": "この論文に基づく説明。", "source_blocks": [blocks[0]["id"]]}
        return {
            "explanation": [claim],
            "findings": [claim],
            "limitations": [claim],
            "terms": [{"en": "adaptive DBS", "ja": "適応型DBS"}],
        }, {"model": self.model, "input_tokens": 200, "output_tokens": 100}

    def summarize(self, blocks):
        claim = {
            "text": "この論文で報告された内容と限界を示します。" * 9,
            "source_blocks": [blocks[0]["id"]],
        }
        return {
            key: [claim] for key in ("purpose", "methods", "results", "limitations")
        }, {"input_tokens": 100, "output_tokens": 50}


@pytest.fixture
def prepared(tmp_path):
    library = tmp_path / "library"
    note = library / "A" / "paper.md"
    note.parent.mkdir(parents=True)
    note.write_text(HEADER + BODY + TAIL, encoding="utf-8")
    fake = FakeTranslator()
    service = TranslationService(library, "test-model", translator=fake)
    return service, note, fake


def test_environment_precedence_without_interpolation(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "os-value")
    (tmp_path / ".env").write_text("OPENAI_API_KEY=file-value\n", encoding="utf-8")
    load_local_environment(tmp_path)
    import os

    assert os.getenv("OPENAI_API_KEY") == "os-value"
    monkeypatch.delenv("OPENAI_API_KEY")
    (tmp_path / ".env").write_text(
        "OPENAI_API_KEY='literal-${HOME}'\n", encoding="utf-8"
    )
    load_local_environment(tmp_path)
    assert os.getenv("OPENAI_API_KEY") == "literal-${HOME}"
    monkeypatch.delenv("OPENAI_API_KEY")


def test_translation_defaults_off():
    assert not TranslationSettings.from_settings({}).enabled
    with pytest.raises(ValueError):
        TranslationSettings.from_settings({"translation": {"enabled": "false"}})


def test_bilingual_preserves_original_numbers_images_tables_and_notes(prepared):
    service, note, fake = prepared
    original = note.read_text(encoding="utf-8")
    start, end = locate_legacy_body(original)
    assert original[end:].startswith("## Related Papers")
    job_id = service.enqueue(note, "10.123/test")
    assert service.enqueue(note, "10.123/test") == job_id
    result = service.run(job_id)
    assert result["status"] == "complete"
    translated = note.read_text(encoding="utf-8")
    assert translated.split("\n---\n", 1)[0] == original.split("\n---\n", 1)[0]
    assert "[PDF](paper.pdf)" in translated
    assert translated.count(" / Test") == 1
    assert "自分の記録" in translated
    assert "## Related Papers" in translated
    assert "130 Hz" in translated and "0.001" in translated
    assert translated.count("![Figure 1](paper.assets/figure-1.png)") == 1
    assert "| 1 | 59 |" in translated
    assert "> [!quote]- 英語原文" in translated
    assert "1. Smith et al. Original title. 2018." in translated
    for block in parse_body(original[start:end]):
        if block.kind == "paragraph":
            assert "> " + block.source in translated
    backup = service._job_path(job_id).parent / "original.md"
    assert backup.read_text(encoding="utf-8") == original
    calls = fake.calls
    service.run(job_id)
    assert fake.calls == calls
    assert len(service.jobs()) == 1


@pytest.mark.parametrize("bad", ["日本語", "日本語 ⟦P0⟧ ⟦P0⟧", "日本語 ⟦P0⟧ 999"])
def test_reject_changed_numeric_placeholders(bad):
    unit = parse_body("There are 6 patients.")[0].units[0]
    with pytest.raises(InvalidTranslation):
        unit.restore(bad)


def test_reject_table_structure_changes():
    unit = parse_body("| Text |\n| --- |\n| A sentence |\n")[0].units[0]
    with pytest.raises(InvalidTranslation):
        unit.restore("日本語 | 追加列")


def test_source_backed_months_and_per_day_allow_arabic_spelling():
    unit = parse_body("From March to January, one session per day.")[0].units[0]
    assert unit.restore("3月から1月まで、1日当たり一回のセッション。")
    with pytest.raises(InvalidTranslation):
        unit.restore("4月から1月まで、1日当たり一回のセッション。")
    with pytest.raises(InvalidTranslation):
        parse_body("A session was recorded.")[0].units[0].restore("1日当たり一回。")


def test_hand_edit_during_translation_kept(prepared):
    service, note, fake = prepared
    original = note.read_text(encoding="utf-8")
    job_id = service.enqueue(note, "test")
    fake.edit = lambda: note.write_text(original + "追記", encoding="utf-8")
    result = service.run(job_id)
    assert result["status"] == "conflict"
    assert note.read_text(encoding="utf-8") == original + "追記"
    assert BEGIN not in note.read_text(encoding="utf-8")


def test_partial_batches_resume_without_repeating_paid_calls(prepared):
    service, note, fake = prepared
    note.write_text(
        HEADER + "\n\n".join("A word " * 1000 for _ in range(5)), encoding="utf-8"
    )
    original = note.read_text(encoding="utf-8")
    job_id = service.enqueue(note, "test")
    fake.fail_on = 2
    failed = service.run(job_id)
    assert failed["status"] == "blocked"
    assert failed["translations"]
    assert note.read_text(encoding="utf-8") == original
    saved_ids = set(failed["translations"])
    resumed_fake = FakeTranslator()
    original_translate = resumed_fake.translate

    def translate(units, glossary, context):
        assert not saved_ids.intersection(u["id"] for u in units)
        return original_translate(units, glossary, context)

    resumed_fake.translate = translate
    restarted = TranslationService(
        service.library_root, "test-model", translator=resumed_fake
    )
    assert restarted.run(job_id, retry=True)["status"] == "complete"


def test_deleted_note_is_not_recreated(prepared):
    service, note, _ = prepared
    job_id = service.enqueue(note, "test")
    note.unlink()
    assert service.run(job_id)["reason"] == "missing_note"
    assert not note.exists()


def test_sdk_exception_text_never_saved(prepared):
    service, note, fake = prepared
    secret = "test-secret-should-never-appear"

    def fail(*args):
        raise RuntimeError(secret)

    fake.translate = fail
    job_id = service.enqueue(note, "test")
    assert service.run(job_id)["reason"] == "internal_error"
    for path in service.root.parent.rglob("*"):
        if path.is_file():
            assert secret not in path.read_text(encoding="utf-8")


def test_wiki_stays_stub_and_links_to_existing_source_blocks(prepared):
    service, note, fake = prepared
    job_id = service.enqueue(note, "test")
    service.run(job_id)
    wiki = create_wiki_preview(service, job_id)
    text = wiki.read_text(encoding="utf-8")
    assert "status: stub" in text
    assert "[[library/A/paper#^tr-b0001|" in text
    assert "wiki/concepts/adaptive-dbs" in note.read_text(encoding="utf-8")
    assert "concepts/adaptive-dbs" in (wiki.parent.parent / "index.md").read_text(
        encoding="utf-8"
    )
    create_wiki_preview(service, job_id)
    assert fake.wiki_calls == 1


def test_invalid_response_ids_leave_note_unchanged(prepared):
    service, note, fake = prepared
    original = note.read_text(encoding="utf-8")
    fake.translate = lambda *args: (
        {"units": [], "glossary": []},
        {"input_tokens": 1, "output_tokens": 1},
    )
    job_id = service.enqueue(note, "test")
    assert service.run(job_id)["reason"] == "invalid_translation"
    assert note.read_text(encoding="utf-8") == original


def test_recovers_crash_after_replacing_note(prepared):
    service, note, fake = prepared
    job_id = service.enqueue(note, "test")
    service.run(job_id)
    job = service._read(job_id)
    job["status"] = "running"
    service._save(job)
    calls = fake.calls
    assert service.run(job_id)["status"] == "complete"
    assert fake.calls == calls


def test_missing_key_does_not_change_source(prepared, monkeypatch):
    service, note, _ = prepared
    from src.adapters.openai_translation import OpenAITranslator

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(
        "src.adapters.openai_translation.load_local_environment", lambda: None
    )
    service.translator = OpenAITranslator("test")
    original = note.read_text(encoding="utf-8")
    job_id = service.enqueue(note, "test")
    assert service.run(job_id)["reason"] == "missing_api_key"
    assert note.read_text(encoding="utf-8") == original


def test_original_text_not_dropped_by_long_paragraph_split():
    text = ("abcdefghij " * 1100).strip()
    block = parse_body(text)[0]
    assert "".join(u.source for u in block.units) == text
    assert all(len(u.text) <= 4100 for u in block.units)


def test_preserves_code_and_display_math_with_blank_lines():
    text = "## Example\n\n```python\nx=1\n\ny=2\n```\n\n$$\nx=2\n\ny=3\n$$"
    blocks = parse_body(text)
    assert [b.kind for b in blocks] == ["heading", "source", "source"]


def test_job_paths_are_confined(prepared):
    service, _, _ = prepared
    with pytest.raises(ValueError):
        service._note("../../outside.md")
    with pytest.raises(ValueError):
        service._job_path("../outside")


def test_cli_run_retries_a_blocked_job(prepared, monkeypatch, capsys):
    from src.translation_cli import main

    service, note, fake = prepared
    job_id = service.enqueue(note, "10.123/test")
    fake.fail_on = 1
    assert service.run(job_id)["status"] == "blocked"
    fake.fail_on = None
    messages = []
    service.on_progress = messages.append
    monkeypatch.setattr(
        "src.translation_cli.load_settings",
        lambda _: {"paths": {"library_root": str(service.library_root)}},
    )
    monkeypatch.setattr("src.translation_cli.api_key_available", lambda: True)
    monkeypatch.setattr(
        "src.translation_cli.TranslationService", lambda *args, **kwargs: service
    )
    assert main(["run", "--note", str(note)]) == 0
    assert service._read(job_id)["status"] == "complete"
    assert "complete:" in capsys.readouterr().out
    assert any("翻訳保存:" in message for message in messages)
