(() => {
  const PREFS_KEY = "aifw_theme_prefs_v1";
  const DEFAULT_PREFS = {
    colorMode: "auto",
    primaryColor: "blue",
    themeBase: "slate",
    radiusMode: "default",
    fontFamily: "cairo",
    fontSize: "medium",
    sidebarMode: "light",
    navLayout: "navbar",
    containerWidth: "default",
    navbarBehavior: "sticky",
    navStyle: "attached",
    offcanvasStyle: "attached",
  };
  let savedSnapshot = null;
  let draftPrefs = null;

  function readPrefs() {
    try {
      const serverPrefs = window.__AIFW_SERVER_THEME_PREFS__ || null;
      const raw = localStorage.getItem(PREFS_KEY);
      const localPrefs = raw ? JSON.parse(raw) : {};
      return { ...DEFAULT_PREFS, ...localPrefs, ...(serverPrefs || {}) };
    } catch (_err) {
      return { ...DEFAULT_PREFS };
    }
  }

  function savePrefs(prefs) {
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
      window.__AIFW_SERVER_THEME_PREFS__ = { ...prefs };
    } catch (_err) {
      // Ignore private-mode storage errors while still applying UI state
    }
  }

  async function persistPrefsToServer(prefs) {
    try {
      const csrf = getCsrfToken();
      const resp = await fetch("/api/v1/workspace/theme-prefs", {
        method: "PUT",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          ...(csrf ? { "X-CSRF-Token": csrf } : {}),
        },
        body: JSON.stringify(prefs),
      });
      if (resp.ok) {
        const data = await resp.json();
        if (data && data.preferences) {
          savePrefs(data.preferences);
          return data.preferences;
        }
      }
    } catch (_err) {
      // Keep localStorage saved even when offline or unauthenticated
    }
    return prefs;
  }

  function applyTheme(prefs) {
    const merged = { ...DEFAULT_PREFS, ...(prefs || {}) };
    const sysDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const resolved = merged.colorMode === "auto" ? (sysDark ? "dark" : "light") : merged.colorMode;
    const root = document.documentElement;
    root.setAttribute("data-bs-theme", resolved);
    root.setAttribute("data-theme-primary", merged.primaryColor);
    root.setAttribute("data-theme-base", merged.themeBase);
    root.setAttribute("data-theme-radius", merged.radiusMode);
    root.setAttribute("data-theme-font", merged.fontFamily);
    root.setAttribute("data-theme-font-size", merged.fontSize);
    root.setAttribute("data-sidebar-mode", merged.sidebarMode);
    root.setAttribute("data-nav-layout", merged.navLayout);
    root.setAttribute("data-container-width", merged.containerWidth);
    root.setAttribute("data-navbar-behavior", merged.navbarBehavior);
    root.setAttribute("data-nav-style", merged.navStyle);
    root.setAttribute("data-offcanvas-style", merged.offcanvasStyle);

    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) {
      meta.setAttribute("content", merged.colorMode === "auto" ? "light dark" : resolved);
    }
    syncDrawerButtons(merged);
    window.dispatchEvent(new CustomEvent("aifw:layout-changed", { detail: merged }));
  }

  function syncDrawerButtons(prefs) {
    document.querySelectorAll("[data-pref-key]").forEach((btn) => {
      const key = btn.getAttribute("data-pref-key");
      const val = btn.getAttribute("data-pref-val");
      btn.setAttribute("aria-pressed", String(prefs[key] === val));
    });
  }

  // Odoo-Style Error & Validation Wizard Controller
  function openErrorWizard(payload) {
    const dialog = document.getElementById("aifw-error-wizard");
    if (!dialog) return;

    const kind = payload.kind || "user_error";
    dialog.setAttribute("data-kind", kind);

    const titleEl = document.getElementById("error-wizard-title");
    const idEl = document.getElementById("error-wizard-id");
    const msgEl = document.getElementById("error-wizard-message");
    const listEl = document.getElementById("error-wizard-fields");
    const techEl = document.getElementById("error-wizard-tech");
    const iconEl = document.getElementById("error-wizard-icon");

    if (titleEl) titleEl.textContent = payload.title || "Error";
    if (idEl) {
      const eid = payload.error_id ? `${payload.error_id} · ` : "";
      idEl.textContent = `${eid}HTTP ${payload.status_code || ""}`.trim();
    }
    if (msgEl) msgEl.textContent = payload.message || payload.detail || "";

    if (iconEl) {
      iconEl.className =
        kind === "validation_error"
          ? "ti ti-alert-triangle"
          : kind === "server_error"
          ? "ti ti-bug"
          : "ti ti-info-circle";
    }

    if (listEl) {
      listEl.innerHTML = "";
      const fields = Array.isArray(payload.fields) ? payload.fields : [];
      listEl.hidden = fields.length === 0;
      fields.forEach((item) => {
        const li = document.createElement("li");
        const strong = document.createElement("strong");
        strong.textContent = item.field ? `${item.field}: ` : "";
        li.appendChild(strong);
        li.appendChild(document.createTextNode(item.message || ""));
        listEl.appendChild(li);
      });
    }

    if (techEl) {
      const meta = JSON.stringify(
        {
          error_id: payload.error_id,
          code: payload.code || payload.detail,
          status_code: payload.status_code,
          kind,
          path: payload.path,
        },
        null,
        2
      );
      techEl.textContent = payload.traceback ? `${meta}\n\n${payload.traceback}` : meta;
    }

    if (!dialog.open && typeof dialog.showModal === "function") {
      dialog.showModal();
    }
  }

  function copyErrorDetails() {
    const techEl = document.getElementById("error-wizard-tech");
    if (techEl && navigator.clipboard) {
      navigator.clipboard.writeText(techEl.textContent || "").then(() => {
        notifyToast("تم النسخ", techEl.textContent.slice(0, 60), "info");
      }).catch(() => {});
    }
  }

  function notifyToast(title, body, kind = "info") {
    const host = document.getElementById("aifw-toast-container");
    if (!host) return;
    const colors = {
      success: "var(--success)",
      warning: "var(--warning)",
      error: "var(--danger)",
      info: "var(--accent)",
    };
    const card = document.createElement("div");
    card.className = "card";
    card.setAttribute("role", "status");
    card.style.cssText = `padding:0.75rem 0.95rem;min-width:260px;max-width:360px;background:var(--bg-surface);border-inline-start:4px solid ${colors[kind] || colors.info};box-shadow:var(--shadow-md);display:flex;flex-direction:column;gap:0.2rem`;
    const h = document.createElement("strong");
    h.style.fontSize = "0.88rem";
    h.textContent = title || "";
    const p = document.createElement("span");
    p.style.cssText = "font-size:0.82rem;color:var(--text-muted)";
    p.textContent = body || "";
    card.appendChild(h);
    if (body) card.appendChild(p);
    host.appendChild(card);
    setTimeout(() => {
      card.remove();
    }, 5200);
  }

  function getCsrfToken() {
    const match = document.cookie.match(/(?:^|;\s*)aifw_csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  window.AIFW = {
    openErrorWizard,
    copyErrorDetails,
    notifyToast,
    applyTheme,
    getPrefs: readPrefs,
    getCsrfToken,
  };

  document.body && document.body.addEventListener("aifw:toast", (event) => {
    const d = event.detail || {};
    notifyToast(d.title || "", d.body || "", d.kind || "info");
  });
  window.addEventListener("aifw:toast", (event) => {
    const d = event.detail || {};
    notifyToast(d.title || "", d.body || "", d.kind || "info");
  });

  function injectCsrfIntoForm(form) {
    if (!form || form.tagName !== "FORM") return;
    if ((form.getAttribute("method") || "get").toLowerCase() !== "post") return;
    const token = getCsrfToken();
    if (!token) return;
    let hidden = form.querySelector('input[name="csrf_token"]');
    if (!hidden) {
      hidden = document.createElement("input");
      hidden.type = "hidden";
      hidden.name = "csrf_token";
      form.appendChild(hidden);
    }
    hidden.value = token;
  }

  function syncAllPostForms(root) {
    const scope = root && root.querySelectorAll ? root : document;
    scope.querySelectorAll("form").forEach(injectCsrfIntoForm);
  }

  // Automatic Double-Submit CSRF header injection for HTMX + hidden input for native POST forms
  document.addEventListener("htmx:configRequest", (event) => {
    const token = getCsrfToken();
    if (token && event.detail && event.detail.headers) {
      event.detail.headers["X-CSRF-Token"] = token;
    }
  });

  document.addEventListener("submit", (event) => {
    injectCsrfIntoForm(event.target);
  });

  document.addEventListener("htmx:afterSwap", (event) => {
    syncAllPostForms(event.detail && event.detail.target ? event.detail.target : document);
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => syncAllPostForms(document));
  } else {
    syncAllPostForms(document);
  }

  // Initial sync & cross-tab storage synchronization
  applyTheme(readPrefs());
  window.addEventListener("storage", (event) => {
    if (event.key === PREFS_KEY) applyTheme(readPrefs());
  });
  if (window.matchMedia) {
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
      const current = readPrefs();
      if (current.colorMode === "auto") applyTheme(current);
    });
  }

  // Fallback click-outside dismissal for browsers lacking <dialog closedby="any">
  if (!("closedBy" in HTMLDialogElement.prototype)) {
    const isOutside = (e, dlg) => {
      const r = dlg.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    document.querySelectorAll('dialog[closedby="any"]').forEach((dlg) => {
      let downOutside = false;
      dlg.addEventListener("pointerdown", (e) => {
        downOutside = isOutside(e, dlg);
      });
      dlg.addEventListener("pointerup", (e) => {
        if (downOutside && isOutside(e, dlg)) dlg.close();
      });
    });
  }

  // Reset returnValue on close & revert unsaved theme preview if user dismissed without Save
  document.querySelectorAll("dialog").forEach((dlg) => {
    dlg.addEventListener("close", () => {
      if (dlg.id === "aifw-theme-drawer" && savedSnapshot) {
        applyTheme(savedSnapshot);
        savedSnapshot = null;
        draftPrefs = null;
      }
      dlg.returnValue = "";
    });
  });

  // Delegated click handlers (theme customizer, drawer opener, mobile nav toggle, show password)
  document.addEventListener("click", (event) => {
    const mobileNavBtn = event.target.closest("[data-toggle-mobile-nav]");
    if (mobileNavBtn) {
      const navShell = document.getElementById("app-nav-shell");
      if (navShell) {
        const isOpen = navShell.classList.toggle("is-mobile-open");
        mobileNavBtn.setAttribute("aria-expanded", String(isOpen));
      }
      return;
    }

    const togglePwd = event.target.closest("[data-toggle-password]");
    if (togglePwd) {
      const input = document.getElementById(togglePwd.getAttribute("data-toggle-password") || "");
      if (input) {
        const showing = input.type === "text";
        input.type = showing ? "password" : "text";
        togglePwd.setAttribute("aria-pressed", String(!showing));
      }
      return;
    }

    const openDrawerBtn = event.target.closest("[data-open-theme-drawer]");
    if (openDrawerBtn) {
      const drawer = document.getElementById("aifw-theme-drawer");
      if (drawer && !drawer.open) {
        savedSnapshot = readPrefs();
        draftPrefs = { ...savedSnapshot };
        syncDrawerButtons(draftPrefs);
        drawer.showModal();
      }
      return;
    }

    const prefBtn = event.target.closest("[data-pref-key]");
    if (prefBtn) {
      if (!draftPrefs) draftPrefs = readPrefs();
      draftPrefs[prefBtn.getAttribute("data-pref-key")] = prefBtn.getAttribute("data-pref-val");
      applyTheme(draftPrefs);
      return;
    }

    const saveBtn = event.target.closest("[data-save-theme]");
    if (saveBtn) {
      const toSave = { ...(draftPrefs || readPrefs()) };
      savedSnapshot = null;
      draftPrefs = null;
      savePrefs(toSave);
      applyTheme(toSave);
      persistPrefsToServer(toSave);
      const drawer = document.getElementById("aifw-theme-drawer");
      if (drawer && drawer.open) drawer.close();
      notifyToast(
        saveBtn.getAttribute("data-saved-title") || "Saved",
        saveBtn.getAttribute("data-saved-body") || "",
        "success"
      );
      return;
    }

    if (event.target.closest("[data-reset-theme]")) {
      const resetCopy = { ...DEFAULT_PREFS };
      savedSnapshot = null;
      draftPrefs = { ...resetCopy };
      savePrefs(resetCopy);
      applyTheme(resetCopy);
      persistPrefsToServer(resetCopy);
    }
  });

  // HTMX Error & Validation Wizard listeners (HX-Trigger + fallback responseError)
  document.body.addEventListener("aifw:error-wizard", (event) => {
    if (event.detail) openErrorWizard(event.detail);
  });

  document.body.addEventListener("htmx:responseError", (event) => {
    const xhr = event.detail && event.detail.xhr;
    if (!xhr) return;
    // Skip if HX-Trigger already opened the wizard
    if (xhr.getResponseHeader && (xhr.getResponseHeader("HX-Trigger") || "").includes("aifw:error-wizard")) {
      return;
    }
    try {
      const parsed = JSON.parse(xhr.responseText);
      openErrorWizard(parsed);
    } catch (_e) {
      openErrorWizard({
        kind: xhr.status >= 500 ? "server_error" : "user_error",
        status_code: xhr.status,
        title: `HTTP ${xhr.status}`,
        message: xhr.statusText || "Request failed",
        code: `http.${xhr.status}`,
      });
    }
  });

  // Odoo-style instant @onchange form wiring (`data-onchange-model` on <form>, `data-onchange-field` on inputs)
  document.addEventListener("change", async (event) => {
    const input = event.target && event.target.closest ? event.target.closest("[data-onchange-field]") : null;
    if (!input) return;
    const form = input.closest("form[data-onchange-model]");
    if (!form) return;
    const modelName = form.getAttribute("data-onchange-model");
    const changedField = input.getAttribute("data-onchange-field") || input.getAttribute("name");
    if (!modelName || !changedField) return;

    const values = {};
    const fd = new FormData(form);
    for (const [k, v] of fd.entries()) {
      values[k] = v;
    }
    try {
      const resp = await fetch(`/api/v1/models/${encodeURIComponent(modelName)}/onchange`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": getCookie("aifw_csrftoken") || "" },
        body: JSON.stringify({ changed_field: changedField, values }),
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (data && data.values && typeof data.values === "object") {
        for (const [fname, fval] of Object.entries(data.values)) {
          const targetEl = form.querySelector(`[name="${CSS.escape(fname)}"]`);
          if (targetEl && targetEl !== input && fval !== undefined && fval !== null) {
            if (targetEl.type === "checkbox") {
              targetEl.checked = Boolean(fval);
            } else {
              targetEl.value = String(fval);
            }
          }
        }
      }
      if (data && data.warning && data.warning.message) {
        openErrorWizard({
          kind: "user_error",
          status_code: 200,
          title: data.warning.title || "Notice",
          message: data.warning.message,
          code: "onchange.warning",
        });
      }
    } catch (_err) {
      // Non-blocking UI enhancement
    }
  });

  // Back/Forward popstate hydration for Odoo 18+ clean /app/* URLs
  window.addEventListener("popstate", () => {
    if (window.htmx && window.location.pathname.startsWith("/app")) {
      window.htmx.ajax("GET", window.location.pathname + window.location.search, {
        target: "#app-main",
        swap: "outerHTML",
      });
    }
  });
})();
