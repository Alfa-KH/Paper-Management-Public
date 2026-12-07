/**
 * Paper Management - Reading Room client-side JavaScript.
 *
 * Handles:
 * - obsidian:// URI generation and navigation (open file / search)
 * - Obsidian search button integration
 *
 * Depends on htmx for partial page updates.
 */

/* ============================================================
 * Obsidian URI helpers
 * ============================================================ */

/**
 * Open a file in Obsidian via obsidian://open URI.
 * Fetches the URI from the server API, then navigates to it.
 *
 * @param {string} filePath - Relative path within the vault.
 */
async function openInObsidian(filePath) {
  try {
    const response = await fetch(
      "/api/obsidian/open?file=" + encodeURIComponent(filePath)
    );
    const data = await response.json();
    if (data.uri) {
      window.location.href = data.uri;
    }
  } catch (err) {
    console.error("Failed to generate Obsidian open URI:", err);
  }
}

/**
 * Open Obsidian search with the given query.
 * Fetches the URI from the server API, then navigates to it.
 *
 * @param {string} query - Search query text.
 */
async function searchInObsidian(query) {
  if (!query.trim()) {
    return;
  }
  try {
    const response = await fetch(
      "/api/obsidian/search?q=" + encodeURIComponent(query)
    );
    const data = await response.json();
    if (data.uri) {
      window.location.href = data.uri;
    }
  } catch (err) {
    console.error("Failed to generate Obsidian search URI:", err);
  }
}

/* ============================================================
 * Event listeners
 * ============================================================ */

document.addEventListener("click", function (event) {
  /* Delegation also works after htmx restores a library history entry. */
  if (event.target.closest("#obsidian-search-btn")) {
    var searchInput = document.getElementById("library-search");
    var query = searchInput ? searchInput.value : "";
    searchInObsidian(query);
  }
});

/**
 * Delegate click events for dynamically loaded Obsidian open buttons.
 * Uses event delegation on the document body since inspector content
 * is loaded via htmx.
 */
document.addEventListener("click", function (event) {
  var btn = event.target.closest(".obsidian-open-btn");
  if (btn) {
    event.preventDefault();
    var filePath = btn.getAttribute("data-file");
    if (filePath) {
      openInObsidian(filePath);
    }
  }
});

/* ============================================================
 * Toast notification system
 *
 * Shows brief notifications for import results and actions.
 * Toast types: success (green), warning/unsorted (ochre), error (oxblood).
 * Auto-dismiss after TOAST_DURATION_MS.
 * ============================================================ */

var TOAST_DURATION_MS = 4000;
var TOAST_FADE_MS = 200;

/**
 * Ensure the toast container element exists in the DOM.
 *
 * @returns {HTMLElement} The toast container element.
 */
function getToastContainer() {
  var container = document.getElementById("toast-container");
  if (!container) {
    container = document.createElement("div");
    container.id = "toast-container";
    container.className = "toast-container";
    container.setAttribute("aria-live", "polite");
    document.body.appendChild(container);
  }
  return container;
}

/**
 * Show a toast notification.
 *
 * @param {string} message - The message text to display.
 * @param {"success"|"warning"|"error"} type - Toast variant.
 */
function showToast(message, type) {
  var container = getToastContainer();
  var toast = document.createElement("div");
  toast.className = "toast toast--" + (type || "success");
  toast.textContent = message;
  container.appendChild(toast);

  /* Auto-dismiss */
  setTimeout(function () {
    toast.classList.add("toast--dismissing");
    setTimeout(function () {
      if (toast.parentNode) {
        toast.parentNode.removeChild(toast);
      }
    }, TOAST_FADE_MS);
  }, TOAST_DURATION_MS);
}

/**
 * Listen for htmx custom events to trigger toasts.
 * Server can send HX-Trigger response header with toast data.
 * Example header: HX-Trigger: {"showToast": {"message": "...", "type": "success"}}
 */
document.addEventListener("showToast", function (event) {
  if (event.detail && event.detail.message) {
    showToast(event.detail.message, event.detail.type || "success");
  }
});

/* ============================================================
 * Responsive inspector overlay (md breakpoint)
 *
 * At widths < 1280px the inspector is hidden by CSS.
 * When a paper is clicked via htmx, we show the inspector
 * as an overlay and add a backdrop to dismiss it.
 * ============================================================ */

/**
 * After htmx swaps inspector content, show it as overlay on narrow screens.
 */
document.addEventListener("htmx:afterSwap", function (event) {
  if (event.detail.target && event.detail.target.id === "inspector-panel") {
    var inspector = document.getElementById("inspector-panel");
    if (!inspector) return;

    /* Only activate overlay behavior on narrow viewports */
    if (window.innerWidth < 1280 && inspector.querySelector("[data-selected-paper]")) {
      inspector.classList.add("inspector--visible");
      showInspectorBackdrop();
    } else if (!inspector.querySelector("[data-selected-paper]")) {
      hideInspectorOverlay();
    }
  }
});

/**
 * Show a backdrop behind the inspector overlay; click to dismiss.
 */
function showInspectorBackdrop() {
  var existing = document.getElementById("inspector-backdrop");
  if (existing) {
    existing.classList.add("inspector-backdrop--visible");
    updateLibraryToolbarOffset();
    return;
  }

  var backdrop = document.createElement("div");
  backdrop.id = "inspector-backdrop";
  backdrop.className = "inspector-backdrop inspector-backdrop--visible";
  backdrop.addEventListener("click", function () {
    hideInspectorOverlay();
  });
  document.body.appendChild(backdrop);
  updateLibraryToolbarOffset();
}

/** Keep the library toolbar above the narrow-screen inspector and its backdrop. */
function updateLibraryToolbarOffset() {
  var view = document.getElementById("library-view");
  var toolbar = document.getElementById("library-toolbar");
  var bottom = toolbar ? Math.ceil(toolbar.getBoundingClientRect().bottom) : 0;
  if (view) view.style.setProperty("--library-toolbar-bottom", bottom + "px");
  var backdrop = document.getElementById("inspector-backdrop");
  if (backdrop) backdrop.style.top = bottom + "px";
}

(function () {
  var observer = null;
  function observeToolbar() {
    if (observer) observer.disconnect();
    var toolbar = document.getElementById("library-toolbar");
    if (toolbar && typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(updateLibraryToolbarOffset);
      observer.observe(toolbar);
    }
    updateLibraryToolbarOffset();
  }
  document.addEventListener("DOMContentLoaded", observeToolbar);
  document.addEventListener("htmx:historyRestore", observeToolbar);
  window.addEventListener("resize", updateLibraryToolbarOffset);
})();

/**
 * Hide the inspector overlay and backdrop.
 */
function hideInspectorOverlay() {
  var inspector = document.getElementById("inspector-panel");
  if (inspector) {
    inspector.classList.remove("inspector--visible");
  }
  var backdrop = document.getElementById("inspector-backdrop");
  if (backdrop) {
    backdrop.classList.remove("inspector-backdrop--visible");
  }
}

/* Library filters are server-rendered; only transient UI state lives here. */
document.addEventListener("htmx:configRequest", function (event) {
  if (!document.getElementById("library-view")) return;
  var selected = document.querySelector("#inspector-panel [data-selected-paper]");
  event.detail.headers["X-Library-Paper"] = selected ? selected.dataset.selectedPaper : "";
});

function syncLibraryControls(preserveSearchInput) {
  var state = document.getElementById("library-state");
  var search = document.getElementById("library-search");
  if (!preserveSearchInput && state && search && search.value !== state.dataset.query) {
    search.value = state.dataset.query;
  }
  if (!document.querySelector("#inspector-panel [data-selected-paper]")) {
    hideInspectorOverlay();
  }
}

document.addEventListener("htmx:afterSwap", function (event) {
  if (event.detail.target && event.detail.target.id === "paper-list") {
    var source = event.detail.requestConfig && event.detail.requestConfig.elt;
    // A search response may arrive while the next keystrokes are still debouncing.
    syncLibraryControls(source && source.id === "library-search");
  }
});
document.addEventListener("htmx:historyRestore", function () {
  syncLibraryControls();
});
document.addEventListener("htmx:oobAfterSwap", function () {
  if (!document.querySelector("#inspector-panel [data-selected-paper]")) {
    hideInspectorOverlay();
  }
});

document.addEventListener("libraryChanged", function () {
  if (!document.getElementById("library-view")) return;
  htmx.ajax("GET", "/papers" + window.location.search, {
    source: document.getElementById("library-view"),
    target: "#paper-list",
    swap: "innerHTML"
  });
});

function closeCollectionSidebar() {
  var view = document.getElementById("library-view");
  if (view) view.classList.remove("collections-open");
  var toggle = document.querySelector(".collection-toggle");
  if (toggle) toggle.setAttribute("aria-expanded", "false");
}

document.addEventListener("click", function (event) {
  var view = document.getElementById("library-view");
  if (!view) return;
  var toggle = event.target.closest(".collection-toggle");
  if (toggle) {
    var open = view.classList.toggle("collections-open");
    toggle.setAttribute("aria-expanded", String(open));
  } else if (event.target.closest(".collection-sidebar__item") ||
             !event.target.closest(".collection-sidebar")) {
    closeCollectionSidebar();
  }
});

document.addEventListener("keydown", function (event) {
  if (event.key === "Escape") closeCollectionSidebar();
});

/* Both splitters store widths on the layout parent, outside htmx swaps. */
(function () {
  var panels = [
    { id: "library-sidebar-resizer", target: "collection-sidebar",
      property: "--collection-sidebar-width", key: "paper-management.collection-sidebar-width",
      initial: 150, min: 120, max: 480, breakpoint: 768, direction: 1 },
    { id: "library-inspector-resizer", target: "inspector-panel",
      property: "--library-inspector-width", key: "paper-management.inspector-width",
      initial: 500, min: 280, max: 720, breakpoint: 1280, direction: -1 }
  ];
  var drag = null;
  var useSavedWidths = false;
  try {
    var defaultsVersionKey = "paper-management.panel-defaults-version";
    if (localStorage.getItem(defaultsVersionKey) !== "2") {
      panels.forEach(function (panel) {
        localStorage.setItem(panel.key, String(panel.initial));
      });
      localStorage.setItem(defaultsVersionKey, "2");
    }
    useSavedWidths = true;
  } catch (_) { /* Use the new defaults even if storage is read-only or blocked. */ }
  panels.forEach(function (panel) {
    panel.preferred = panel.initial;
    if (!useSavedWidths) return;
    try {
      var saved = Number(localStorage.getItem(panel.key));
      if (Number.isFinite(saved) && saved >= panel.min && saved <= panel.max) {
        panel.preferred = saved;
      }
    } catch (_) { /* Browser storage is optional. */ }
  });

  function geometry() {
    var view = document.getElementById("library-view");
    var rail = document.getElementById("initial-rail");
    if (!view || !rail || window.innerWidth < 768) return null;
    var handles = panels.reduce(function (sum, panel) {
      var handle = document.getElementById(panel.id);
      return sum + (handle ? handle.getBoundingClientRect().width : 0);
    }, 0);
    return {
      view: view,
      // Reserve at least 320px for the paper list, even with both panels expanded.
      budget: Math.floor(view.getBoundingClientRect().width
        - rail.getBoundingClientRect().width - handles - 320)
    };
  }

  function bounds(panel, layout) {
    var other = panels[panel === panels[0] ? 1 : 0];
    var otherElement = document.getElementById(other.target);
    var otherWidth = window.innerWidth >= other.breakpoint && otherElement
      ? otherElement.getBoundingClientRect().width : 0;
    return Math.max(panel.min, Math.min(panel.max, layout.budget - otherWidth));
  }

  function updateBounds(layout) {
    panels.forEach(function (panel) {
      var handle = document.getElementById(panel.id);
      if (handle && window.innerWidth >= panel.breakpoint) {
        handle.setAttribute("aria-valuemax", String(bounds(panel, layout)));
      }
    });
  }

  function setWidth(panel, width, layout) {
    layout.view.style.setProperty(panel.property, width + "px");
    document.getElementById(panel.id).setAttribute("aria-valuenow", String(width));
  }

  function applyWidth(panel, width) {
    var layout = geometry();
    if (!layout || window.innerWidth < panel.breakpoint) return;
    var actual = Math.round(Math.max(panel.min, Math.min(bounds(panel, layout), width)));
    setWidth(panel, actual, layout);
    updateBounds(layout);
    return actual;
  }

  function restoreWidths() {
    var layout = geometry();
    if (!layout) return;
    var left = panels[0], right = panels[1];
    var rightVisible = window.innerWidth >= right.breakpoint;
    // On a smaller viewport, fit both preferences without changing the saved values.
    var leftWidth = Math.max(left.min, Math.min(left.preferred, left.max,
      layout.budget - (rightVisible ? right.min : 0)));
    setWidth(left, leftWidth, layout);
    if (rightVisible) {
      setWidth(right, Math.max(right.min, Math.min(right.preferred, right.max,
        layout.budget - leftWidth)), layout);
    }
    updateBounds(layout);
  }

  function saveWidth(panel, width) {
    if (width === undefined) return;
    panel.preferred = width;
    try { localStorage.setItem(panel.key, String(width)); } catch (_) { /* Optional. */ }
  }

  function finishDrag(cancel) {
    if (!drag) return;
    var active = drag;
    drag = null;
    if (cancel) applyWidth(active.panel, active.startWidth);
    else saveWidth(active.panel, Number(active.handle.getAttribute("aria-valuenow")));
    document.body.classList.remove("library-resizing");
    active.handle.classList.remove("library-panel-resizer--active");
    if (active.handle.hasPointerCapture(active.pointerId)) {
      active.handle.releasePointerCapture(active.pointerId);
    }
  }

  function panelFor(target) {
    return panels.find(function (panel) { return target.id === panel.id; });
  }

  document.addEventListener("pointerdown", function (event) {
    var panel = panelFor(event.target);
    if (!panel || event.button !== 0 || !event.isPrimary
        || window.innerWidth < panel.breakpoint) return;
    event.preventDefault();
    var handle = event.target;
    handle.focus({ preventScroll: true });
    drag = {
      panel: panel, handle: handle, pointerId: event.pointerId, startX: event.clientX,
      startWidth: document.getElementById(panel.target).getBoundingClientRect().width
    };
    handle.setPointerCapture(event.pointerId);
    document.body.classList.add("library-resizing");
    handle.classList.add("library-panel-resizer--active");
  });
  document.addEventListener("pointermove", function (event) {
    if (drag && event.pointerId === drag.pointerId) {
      applyWidth(drag.panel, drag.startWidth
        + (event.clientX - drag.startX) * drag.panel.direction);
    }
  });
  document.addEventListener("pointerup", function (event) {
    if (drag && event.pointerId === drag.pointerId) finishDrag(false);
  });
  document.addEventListener("pointercancel", function (event) {
    if (drag && event.pointerId === drag.pointerId) finishDrag(true);
  });
  document.addEventListener("lostpointercapture", function (event) {
    if (drag && event.pointerId === drag.pointerId) finishDrag(true);
  });
  document.addEventListener("dblclick", function (event) {
    var panel = panelFor(event.target);
    if (panel) saveWidth(panel, applyWidth(panel, panel.initial));
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && drag) {
      finishDrag(true);
      return;
    }
    var panel = panelFor(event.target);
    if (!panel) return;
    var width = Number(event.target.getAttribute("aria-valuenow"));
    var step = (event.shiftKey ? 40 : 10) * panel.direction;
    if (event.key === "ArrowLeft") width -= step;
    else if (event.key === "ArrowRight") width += step;
    else if (event.key === "Home") width = panel.min;
    else if (event.key === "End") width = Number(event.target.getAttribute("aria-valuemax"));
    else return;
    event.preventDefault();
    saveWidth(panel, applyWidth(panel, width));
  });
  window.addEventListener("resize", function () {
    finishDrag(true);
    restoreWidths();
  });
  window.addEventListener("blur", function () { finishDrag(true); });
  document.addEventListener("DOMContentLoaded", restoreWidths);
  document.addEventListener("htmx:historyRestore", restoreWidths);
})();
