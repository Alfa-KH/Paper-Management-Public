"""Collection filtering exercises real services against in-memory repositories."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.application.collection_service import CollectionAppService
from src.application.library_service import LibraryAppService
from src.domain.collection import Collection, CollectionId, PaperRef
from src.domain.paper import PaperId
from tests.web.conftest import make_paper


@pytest.fixture()
def library_data(client):
    papers = [
        make_paper(paper_id="10.1234/a", family="Anderson", title="Alpha brain study"),
        make_paper(paper_id="10.1234/b", family="Brown", title="Beta brain study"),
        make_paper(
            paper_id="10.1234/c", family="Clark", title="Brain outside collection"
        ),
        make_paper(paper_id="10.1234/d", family="山田", title="Japanese brain study"),
    ]
    store = {p.id: p for p in papers}
    group = Collection(CollectionId("group"), "PD_LFP")
    for paper in (papers[0], papers[1], papers[3]):
        group.add_paper(PaperRef(paper.id))
    group.add_paper(PaperRef(PaperId("10.1234/missing")))
    empty = Collection(CollectionId("empty"), "Empty")
    other = Collection(CollectionId("other"), "Other")
    other.add_paper(PaperRef(papers[0].id))
    collections = {c.id: c for c in (group, empty, other)}
    paper_repo = MagicMock()
    paper_repo.find_all.side_effect = lambda: list(store.values())
    paper_repo.find_by_id.side_effect = store.get
    paper_repo.delete.side_effect = lambda pid: store.pop(pid, None)
    collection_repo = MagicMock()
    collection_repo.find_all.side_effect = lambda: list(collections.values())
    collection_repo.find_by_id.side_effect = collections.get
    client.app.state.library_service = LibraryAppService(paper_repo)
    client.app.state.collection_service = CollectionAppService(
        collection_repo, paper_repo
    )
    return SimpleNamespace(papers=papers, store=store, group=group, repo=paper_repo)


def ids(response):
    return [p.id.value for p in response.context["papers"]]


@pytest.mark.parametrize("path", ["/", "/papers"])
def test_collection_and_combined_filters(client, library_data, path):
    response = client.get(
        path, params={"collection_id": "group", "q": "brain", "letter": "b"}
    )
    assert ids(response) == ["10.1234/b"]
    assert response.context["letter_counts"]["A"] == 1
    assert response.context["letter_counts"]["B"] == 1
    assert response.context["letter_counts"]["C"] == 0
    assert response.context["collection_counts"]["group"] == 3
    assert response.context["active_letter"] == "B"


def test_sidebar_links_reset_filters_and_encode_hash(client, library_data):
    response = client.get("/?collection_id=group&q=brain&letter=B")
    assert 'hx-get="/papers?collection_id=other"' in response.text
    assert 'hx-get="/papers?collection_id=other&amp;q=' not in response.text
    assert "letter=%23" in response.text
    assert response.context["collection_counts"]["empty"] == 0
    assert [c.name for c in response.context["collections"]] == [
        "Empty",
        "Other",
        "PD_LFP",
    ]
    all_letters_url = response.context["filter_url"](letter="")
    assert all_letters_url == "/?collection_id=group&q=brain"


def test_no_filter_and_scoped_author_sort(client, library_data):
    assert len(ids(client.get("/"))) == 4
    assert ids(client.get("/papers?collection_id=group")) == [
        "10.1234/a",
        "10.1234/b",
        "10.1234/d",
    ]
    response = client.get("/papers?collection_id=group&letter=%23")
    assert ids(response) == ["10.1234/d"]
    assert response.headers["HX-Push-Url"] == "/?collection_id=group&letter=%23"


@pytest.mark.parametrize("path", ["/", "/papers"])
def test_empty_missing_and_no_matches_are_distinct(client, library_data, path):
    empty = client.get(path + "?collection_id=empty")
    missing = client.get(path + "?collection_id=unknown")
    no_matches = client.get(path + "?collection_id=group&q=unmatched")
    assert ids(empty) == ids(missing) == ids(no_matches) == []
    assert empty.context["collection_empty"]
    assert missing.context["collection_missing"]
    assert not no_matches.context["collection_empty"]
    assert "コレクションが見つかりません" in missing.text
    assert "条件を変更して再検索してください" in no_matches.text


def test_selected_inspector_cleared_only_when_needed(client, library_data):
    headers = {
        "HX-Current-URL": "http://localhost/?collection_id=group",
        "X-Library-Paper": "10.1234/a",
    }
    assert not client.get(
        "/papers?collection_id=group&q=brain", headers=headers
    ).context["clear_inspector"]
    assert client.get("/papers?collection_id=group&letter=B", headers=headers).context[
        "clear_inspector"
    ]
    # Even a paper shared by both groups must be deselected on a collection switch.
    assert client.get("/papers?collection_id=other", headers=headers).context[
        "clear_inspector"
    ]


def test_rescan_retains_filters_and_updates_counts(client, library_data):
    library_data.store.pop(PaperId("10.1234/a"))
    response = client.post(
        "/library/rescan",
        headers={
            "HX-Current-URL": "http://localhost/?collection_id=group&q=brain&letter=B"
        },
    )
    assert ids(response) == ["10.1234/b"]
    assert response.context["collection_counts"]["group"] == 2
    library_data.repo.scan.assert_called_once()


def test_delete_retains_filters_and_cleans_counts(client, library_data):
    response = client.post(
        "/papers/10.1234/b/delete",
        headers={"HX-Current-URL": "http://localhost/?collection_id=group&letter=B"},
    )
    assert ids(response) == []
    assert response.context["collection_counts"]["group"] == 2
    assert 'id="collection-sidebar"' in response.text
    assert 'id="paper-list" hx-swap-oob="innerHTML"' in response.text


def test_add_emits_refresh_and_count_updates(client, library_data):
    response = client.post("/collections/group/papers/10.1234/c/add")
    assert response.status_code == 204
    assert "libraryChanged" in response.headers["HX-Trigger"]
    refreshed = client.get("/papers?collection_id=group")
    assert refreshed.context["collection_counts"]["group"] == 4
    assert "10.1234/c" in ids(refreshed)


def test_legacy_fields_combine_with_collection_and_query(client, library_data):
    response = client.get("/papers?collection_id=group&q=brain&author=Brown&year=2024")
    assert ids(response) == ["10.1234/b"]


def test_layout_class_only_applies_to_library(client, library_data):
    assert 'class="layout-container library-layout"' in client.get("/").text
    assert 'id="collection-sidebar"' not in client.get("/collections").text
