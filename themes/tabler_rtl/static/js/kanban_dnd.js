(function () {
  "use strict";

  function updateColumnCounts(board) {
    board.querySelectorAll("[data-kanban-list]").forEach(function (listEl) {
      var stg = listEl.getAttribute("data-stage");
      var badge = board.querySelector('[data-stage-count="' + stg + '"]');
      if (badge) {
        badge.textContent = String(listEl.querySelectorAll("[data-kanban-card]").length);
      }
    });
  }

  async function persistStageMove(card, newStage, fromList, oldIndex, board) {
    var moveUrl = card.getAttribute("data-move-url");
    if (!moveUrl || !newStage) return;

    updateColumnCounts(board);
    card.classList.add("is-saving");

    try {
      var body = new URLSearchParams();
      body.set("stage", newStage);
      var csrfToken = window.AIFW && window.AIFW.getCsrfToken ? window.AIFW.getCsrfToken() : "";
      var reqHeaders = {
        "Content-Type": "application/x-www-form-urlencoded",
        "HX-Request": "true",
      };
      if (csrfToken) reqHeaders["X-CSRF-Token"] = csrfToken;
      var resp = await fetch(moveUrl, {
        method: "POST",
        headers: reqHeaders,
        credentials: "same-origin",
        body: body.toString(),
      });

      if (!resp.ok) {
        throw new Error("Stage update failed (" + resp.status + ")");
      }

      card.classList.remove("is-saving");
      card.classList.add("is-saved");
      setTimeout(function () {
        card.classList.remove("is-saved");
      }, 900);
    } catch (err) {
      card.classList.remove("is-saving");
      // Revert DOM position cleanly on server failure (e.g. 403 permission error)
      if (fromList) {
        var ref = fromList.children[oldIndex] || null;
        fromList.insertBefore(card, ref);
        updateColumnCounts(board);
      }
      if (window.aifwShowErrorWizard) {
        window.aifwShowErrorWizard({
          title: "تعذّر نقل البطاقة",
          message: err && err.message ? err.message : "فشل تحديث المرحلة على الخادم.",
        });
      }
    }
  }

  function bindNativeFallback(board) {
    var dragged = null;
    var sourceList = null;

    board.querySelectorAll("[data-kanban-card]").forEach(function (card) {
      card.addEventListener("dragstart", function (e) {
        dragged = card;
        sourceList = card.closest("[data-kanban-list]");
        card.classList.add("o-kanban-chosen");
        if (e.dataTransfer) {
          e.dataTransfer.effectAllowed = "move";
          e.dataTransfer.setData("text/plain", card.getAttribute("data-record-id") || "");
        }
      });
      card.addEventListener("dragend", function () {
        card.classList.remove("o-kanban-chosen");
        board.querySelectorAll(".is-drop-target").forEach(function (el) {
          el.classList.remove("is-drop-target");
        });
      });
    });

    board.querySelectorAll("[data-kanban-list]").forEach(function (listEl) {
      listEl.addEventListener("dragover", function (e) {
        e.preventDefault();
        listEl.classList.add("is-drop-target");
      });
      listEl.addEventListener("dragleave", function () {
        listEl.classList.remove("is-drop-target");
      });
      listEl.addEventListener("drop", function (e) {
        e.preventDefault();
        listEl.classList.remove("is-drop-target");
        if (!dragged || listEl === sourceList) return;
        var prevList = sourceList;
        listEl.appendChild(dragged);
        persistStageMove(dragged, listEl.getAttribute("data-stage"), prevList, 0, board);
        dragged = null;
        sourceList = null;
      });
    });
  }

  function initKanbanBoards() {
    document.querySelectorAll('[data-kanban-board][data-draggable="true"]').forEach(function (board) {
      if (board.dataset.dndInitialized === "true") return;
      board.dataset.dndInitialized = "true";

      var groupName = "kanban-" + (board.getAttribute("data-kanban-board") || "default");

      if (typeof window.Sortable === "function") {
        board.querySelectorAll("[data-kanban-list]").forEach(function (listEl) {
          window.Sortable.create(listEl, {
            group: groupName,
            animation: 180,
            ghostClass: "o-kanban-ghost",
            chosenClass: "o-kanban-chosen",
            onEnd: function (evt) {
              if (!evt || !evt.item || evt.to === evt.from) return;
              var newStage = evt.to.getAttribute("data-stage");
              persistStageMove(evt.item, newStage, evt.from, evt.oldIndex || 0, board);
            },
          });
        });
      } else {
        bindNativeFallback(board);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", initKanbanBoards);
  document.addEventListener("htmx:afterSwap", initKanbanBoards);
  document.addEventListener("htmx:afterSettle", initKanbanBoards);
})();
