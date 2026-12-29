(() => {
  // Progressive enhancement: show/hide password toggle for sign-in form
  document.addEventListener("click", (event) => {
    const toggleBtn = event.target.closest("[data-toggle-password]");
    if (!toggleBtn) return;
    const targetId = toggleBtn.getAttribute("data-toggle-password");
    const input = targetId ? document.getElementById(targetId) : null;
    if (!input) return;
    const showing = input.type === "text";
    input.type = showing ? "password" : "text";
    toggleBtn.setAttribute("aria-pressed", String(!showing));
  });

  // Ensure Back/Forward history navigation re-hydrates clean /app/* URLs via HTMX when available
  window.addEventListener("popstate", () => {
    if (window.htmx && window.location.pathname.startsWith("/app")) {
      window.htmx.ajax("GET", window.location.pathname + window.location.search, {
        target: "#app-main",
        swap: "outerHTML",
      });
    }
  });
})();
