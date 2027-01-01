(() => {
  const PREFS_KEY = "aifw_theme_prefs_v1";
  const DEFAULT_PREFS = {
    colorMode: "auto",
    primaryColor: "blue",
    radiusMode: "default",
    sidebarMode: "light",
  };

  function readPrefs() {
    try {
      const raw = localStorage.getItem(PREFS_KEY);
      return raw ? { ...DEFAULT_PREFS, ...JSON.parse(raw) } : { ...DEFAULT_PREFS };
    } catch (_err) {
      return { ...DEFAULT_PREFS };
    }
  }

  function savePrefs(prefs) {
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
    } catch (_err) {
      // Ignore private-mode storage errors while still applying UI state
    }
  }

  function applyTheme(prefs) {
    const sysDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const resolved = prefs.colorMode === "auto" ? (sysDark ? "dark" : "light") : prefs.colorMode;
    const root = document.documentElement;
    root.setAttribute("data-bs-theme", resolved);
    root.setAttribute("data-theme-primary", prefs.primaryColor);
    root.setAttribute("data-theme-radius", prefs.radiusMode);
    root.setAttribute("data-sidebar-mode", prefs.sidebarMode);

    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) {
      meta.setAttribute("content", prefs.colorMode === "auto" ? "light dark" : resolved);
    }
    syncDrawerButtons(prefs);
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
    const msgEl = document.getElementById("error-wizard-message");
    const listEl = document.getElementById("error-wizard-fields");
    const techEl = document.getElementById("error-wizard-tech");
    const iconEl = document.getElementById("error-wizard-icon");

    if (titleEl) titleEl.textContent = payload.title || "Error";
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
      techEl.textContent = JSON.stringify(
        {
          code: payload.code || payload.detail,
          status_code: payload.status_code,
          kind,
        },
        null,
        2
      );
    }

    if (!dialog.open && typeof dialog.showModal === "function") {
      dialog.showModal();
    }
  }

  function getCsrfToken() {
    const match = document.cookie.match(/(?:^|;\s*)aifw_csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  window.AIFW = {
    openErrorWizard,
    applyTheme,
    getPrefs: readPrefs,
    getCsrfToken,
  };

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

  // Reset returnValue on close per Modern Web Guidance
  document.querySelectorAll("dialog").forEach((dlg) => {
    dlg.addEventListener("close", () => {
      dlg.returnValue = "";
    });
  });

  // Delegated click handlers (theme customizer, drawer opener, show password)
  document.addEventListener("click", (event) => {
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
      if (drawer && !drawer.open) drawer.showModal();
      return;
    }

    const prefBtn = event.target.closest("[data-pref-key]");
    if (prefBtn) {
      const prefs = readPrefs();
      prefs[prefBtn.getAttribute("data-pref-key")] = prefBtn.getAttribute("data-pref-val");
      savePrefs(prefs);
      applyTheme(prefs);
      return;
    }

    if (event.target.closest("[data-reset-theme]")) {
      savePrefs(DEFAULT_PREFS);
      applyTheme(DEFAULT_PREFS);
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
