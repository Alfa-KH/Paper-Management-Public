"""Library routes: paper listing, search, initial-letter filtering, obsidian URI.

Serves the main library page and htmx partials for the paper list.
Also provides a rescan endpoint for rebuilding the paper cache from
the library toolbar.
"""

from __future__ import annotations

import json
import logging
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

from src.web.app import (
    get_library_service,
    get_templates,
    get_vault_name_from_state,
)
from src.web.i18n import translate_for_request
from src.web.library_view import LibraryFilters, build_library_context

router = APIRouter()

logger = logging.getLogger(__name__)


# ============================================================
# Helpers
# ============================================================


def _build_obsidian_open_uri(
    vault_name: str,
    file_path: str,
) -> str:
    """Build obsidian://open URI for a file.

    Args:
        vault_name: Obsidian vault name.
        file_path: Relative path within the vault.

    Returns:
        obsidian:// URI string.
    """
    encoded_vault = quote(vault_name, safe="")
    encoded_path = quote(file_path, safe="/")
    return f"obsidian://open?vault={encoded_vault}&file={encoded_path}"


def _build_obsidian_search_uri(
    vault_name: str,
    query_text: str,
) -> str:
    """Build obsidian://search URI.

    Args:
        vault_name: Obsidian vault name.
        query_text: Search query text.

    Returns:
        obsidian:// URI string.
    """
    encoded_vault = quote(vault_name, safe="")
    encoded_query = quote(query_text, safe="")
    return f"obsidian://search?vault={encoded_vault}&query={encoded_query}"


# ============================================================
# Routes
# ============================================================


@router.get("/", response_class=HTMLResponse)
async def library_page(
    request: Request,
    letter: str = Query(default=""),
    q: str = Query(default=""),
    author: str = Query(default=""),
    year: int | None = Query(default=None),
    tag: str = Query(default=""),
    collection_id: str = Query(default=""),
) -> HTMLResponse:
    """Render the library with collection, initial, list and inspector columns."""
    context = build_library_context(
        request, LibraryFilters(collection_id, letter, q, author, year, tag)
    )
    context["vault_name"] = get_vault_name_from_state(request)
    return get_templates().TemplateResponse(request, "library.html", context)


@router.get("/papers", response_class=HTMLResponse)
async def paper_list_partial(
    request: Request,
    letter: str = Query(default=""),
    q: str = Query(default=""),
    author: str = Query(default=""),
    year: int | None = Query(default=None),
    tag: str = Query(default=""),
    collection_id: str = Query(default=""),
) -> HTMLResponse:
    """Refresh papers and the associated navigation in one htmx response."""
    filters = LibraryFilters(collection_id, letter, q, author, year, tag)
    response = get_templates().TemplateResponse(
        request,
        "partials/library_results.html",
        build_library_context(request, filters),
    )
    response.headers["HX-Push-Url"] = filters.url()
    return response


@router.post("/library/rescan", response_class=HTMLResponse)
async def rescan_from_library(request: Request) -> HTMLResponse:
    """Rescan the paper library and return a refreshed paper list partial.

    Called from the toolbar rescan button via htmx. Triggers
    LibraryAppService.rescan() to rebuild the in-memory cache,
    then returns the library results partial for htmx swap into
    #paper-list. Sends an HX-Trigger header to fire the showToast
    event on the client.
    """
    templates = get_templates()
    service = get_library_service(request)

    paper_count = service.rescan()
    logger.info("Library rescan triggered from toolbar: %d papers found", paper_count)

    # Fetch refreshed paper list
    context = build_library_context(request, LibraryFilters.from_current_url(request))

    # Build the HX-Trigger payload for toast notification
    toast_payload = json.dumps(
        {
            "showToast": {
                "message": translate_for_request(
                    request,
                    "library.rescan_done",
                    count=paper_count,
                ),
                "type": "success",
            }
        }
    )

    response = templates.TemplateResponse(
        request,
        "partials/library_results.html",
        context,
    )
    response.headers["HX-Trigger"] = toast_payload
    return response


@router.get("/api/obsidian/open")
async def obsidian_open_uri(
    request: Request,
    file_path: str = Query(..., alias="file"),
) -> dict[str, str]:
    """Generate obsidian://open URI for a file.

    Args:
        file_path: Relative path within the vault.

    Returns:
        JSON with the obsidian URI.
    """
    vault_name = get_vault_name_from_state(request)
    uri = _build_obsidian_open_uri(vault_name, file_path)
    return {"uri": uri}


@router.get("/api/obsidian/search")
async def obsidian_search_uri(
    request: Request,
    q: str = Query(...),
) -> dict[str, str]:
    """Generate obsidian://search URI.

    Args:
        q: Search query text.

    Returns:
        JSON with the obsidian URI.
    """
    vault_name = get_vault_name_from_state(request)
    uri = _build_obsidian_search_uri(vault_name, q)
    return {"uri": uri}
