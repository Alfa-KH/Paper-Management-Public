"""Shared library filters and presentation state for full and partial renders."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import Request

from src.application.library_service import SearchQuery
from src.web.app import INITIAL_LETTERS, get_collection_service, get_library_service


@dataclass(frozen=True)
class LibraryFilters:
    collection_id: str = ""
    letter: str = ""
    q: str = ""
    author: str = ""
    year: int | None = None
    tag: str = ""

    @classmethod
    def from_current_url(cls, request: Request) -> LibraryFilters:
        """Recover library state for mutations without changing their API bodies."""
        url = urlsplit(request.headers.get("HX-Current-URL", ""))
        if url.path != "/":
            return cls()
        values = {k: v[-1] for k, v in parse_qs(url.query).items()}
        try:
            year = int(values["year"]) if values.get("year") else None
        except ValueError:
            year = None
        return cls(
            **{
                k: values.get(k, "")
                for k in ("collection_id", "letter", "q", "author", "tag")
            },
            year=year,
        )

    def url(self, **changes: str) -> str:
        values = {
            "collection_id": self.collection_id,
            "letter": self.letter.upper(),
            "q": self.q,
            "author": self.author,
            "year": self.year,
            "tag": self.tag,
        }
        values.update(changes)
        query = urlencode({k: v for k, v in values.items() if v not in ("", None)})
        return "/" + ("?" + query if query else "")


def build_library_context(request: Request, filters: LibraryFilters) -> dict:
    """Intersect collection, search and initials; count only live references."""
    service = get_library_service(request)
    collection_service = get_collection_service(request)
    all_papers = service.list_all()
    live_ids = {paper.id.value for paper in all_papers}
    collections = collection_service.list_collections()
    collection = next(
        (item for item in collections if item.id.value == filters.collection_id), None
    )
    missing = bool(filters.collection_id and collection is None)
    member_ids = (
        {ref.paper_id.value for ref in collection.paper_refs} if collection else set()
    )
    scope = (
        [p for p in all_papers if p.id.value in member_ids]
        if filters.collection_id
        else all_papers
    )

    # Preserve the existing service interfaces; combine their results by identity.
    papers = scope
    if filters.q:
        matched = {p.id for p in service.fulltext_search(filters.q)}
        papers = [p for p in papers if p.id in matched]
    if filters.author or filters.year is not None or filters.tag:
        matched = {
            p.id
            for p in service.search(
                SearchQuery(author=filters.author, year=filters.year, tag=filters.tag)
            )
        }
        papers = [p for p in papers if p.id in matched]
    counts = dict.fromkeys(INITIAL_LETTERS, 0)
    for paper in papers:
        counts[paper.initial_letter.letter] += 1
    if filters.letter:
        matched = {p.id for p in service.list_by_initial(filters.letter.upper())}
        papers = [p for p in papers if p.id in matched]
    papers = sorted(papers, key=lambda p: p.metadata.first_author.family_name.lower())

    selected_id = request.headers.get("X-Library-Paper", "")
    previous = LibraryFilters.from_current_url(request)
    clear_inspector = previous.collection_id != filters.collection_id or bool(
        selected_id and selected_id not in {p.id.value for p in papers}
    )
    return {
        "papers": papers,
        "collections": collections,
        "collection_counts": {
            item.id.value: len({r.paper_id.value for r in item.paper_refs} & live_ids)
            for item in collections
        },
        "all_count": len(all_papers),
        "collection_id": filters.collection_id,
        "collection_missing": missing,
        "collection_empty": bool(collection and not scope),
        "initial_letters": INITIAL_LETTERS,
        "letter_counts": counts,
        "active_letter": filters.letter.upper(),
        "search_query": filters.q,
        "search_author": filters.author,
        "search_year": filters.year,
        "search_tag": filters.tag,
        "filter_url": filters.url,
        "collection_url": lambda cid: LibraryFilters(collection_id=cid).url(),
        "clear_inspector": clear_inspector,
    }
