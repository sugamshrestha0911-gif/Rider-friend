(() => {
  const btn = document.getElementById("phoneLinkBtn");
  if (!btn) return;

  let modal = null;

  function copyText(text, triggerBtn) {
    const onCopied = () => {
      const prev = triggerBtn.textContent;
      triggerBtn.textContent = "Copied!";
      setTimeout(() => {
        triggerBtn.textContent = prev;
      }, 1400);
    };

    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(onCopied).catch(() => fallbackCopy(text, onCopied));
    } else {
      fallbackCopy(text, onCopied);
    }
  }

  function fallbackCopy(text, cb) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      cb();
    } catch (_) {}
    document.body.removeChild(ta);
  }

  function ensureModal() {
    if (modal) return modal;
    modal = document.createElement("div");
    modal.className = "mobile-modal-backdrop";
    modal.innerHTML = `
      <div class="mobile-modal-card" role="dialog" aria-modal="true" aria-label="Open on Mobile Phone">
        <div class="mobile-modal-head">
          <strong>&#128241; Open on Mobile Phone</strong>
          <button type="button" class="warn-close" id="mobileModalCloseBtn" aria-label="Close">&times;</button>
        </div>
        <p class="mobile-modal-note">
          Connect your phone to the same Wi-Fi or PC Hotspot, then open one of these links:
        </p>
        <div id="mobileLinksList" class="mobile-links-list">Loading network links...</div>
        <div class="mobile-modal-tip">
          Tip: If the phone cannot connect, allow port <strong>8000</strong> in Windows Defender Firewall or run <code>scripts\\run_server.ps1</code>.
        </div>
      </div>
    `;
    document.body.appendChild(modal);
    modal.addEventListener("click", (e) => {
      if (e.target === modal || e.target.id === "mobileModalCloseBtn") {
        modal.classList.remove("open");
      }
    });
    return modal;
  }

  async function openModal() {
    const el = ensureModal();
    el.classList.add("open");
    const list = el.querySelector("#mobileLinksList");
    list.textContent = "Detecting LAN IP...";

    try {
      const r = await fetch("/api/network-info");
      const data = await r.json();
      const riderUrls = data.rider_urls || [];
      const homeUrls = data.urls || [];
      const rows = [];

      riderUrls.forEach((u) => rows.push({ label: "Rider Navigation", url: u }));
      homeUrls.forEach((u) => rows.push({ label: "Weather & AQI Hub", url: u }));

      if (!rows.length) {
        const fallbackOrigin = window.location.origin;
        rows.push({ label: "Current Page", url: `${fallbackOrigin}/rider` });
      }

      list.innerHTML = "";
      rows.forEach((item) => {
        const row = document.createElement("div");
        row.className = "mobile-url-row";
        row.innerHTML = `
          <div style="min-width:0; flex:1;">
            <div class="mobile-url-label">${item.label}</div>
            <a href="${item.url}" class="mobile-url-text" target="_blank" rel="noopener">${item.url}</a>
          </div>
          <button type="button" class="btn btn-sm btn-primary">Copy</button>
        `;
        row.querySelector("button").addEventListener("click", (ev) => copyText(item.url, ev.currentTarget));
        list.appendChild(row);
      });
    } catch (_) {
      list.textContent = "Could not detect network address. Check server connection.";
    }
  }

  btn.addEventListener("click", openModal);
})();
