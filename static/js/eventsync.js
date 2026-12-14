/**
 * EventSync - Live Workshop Check-In
 * - Real-time SSE client with polling fallback & stale/disconnected detection
 * - Direction-aware 3D slide-to-slide deck transitions (keyboard, swipe, auto-play)
 * - Smooth page-to-page transition curtain
 * - Live SVG circular attendance rings, countdown rings & seat-dot map updates
 * - Royal Dark / Light mode toggle
 */

(() => {
  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";

  function generateUUID() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "idem-" + Date.now() + "-" + Math.random().toString(16).slice(2, 10);
  }

  function formatLocalTime(isoStr) {
    if (!isoStr) return "—";
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime())) return isoStr;
    return dt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // ---------- Smooth Page-to-Page Stage Transitions ----------
  const pageStage = document.getElementById("page-stage");
  const transitionBar = document.getElementById("page-transition-bar");

  document.addEventListener("click", (evt) => {
    const link = evt.target.closest("a[href]");
    if (!link) return;
    if (evt.metaKey || evt.ctrlKey || evt.shiftKey || evt.altKey) return;
    if (link.target === "_blank" || link.hasAttribute("download")) return;
    const href = link.getAttribute("href");
    if (!href || href.startsWith("#") || href.startsWith("mailto:") || href.includes("/export")) return;
    const url = new URL(link.href, window.location.href);
    if (url.origin !== window.location.origin) return;
    if (url.href === window.location.href) return;

    const prefersReduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (prefersReduced || !pageStage) return;

    evt.preventDefault();
    if (transitionBar) transitionBar.classList.add("active");
    pageStage.classList.add("is-leaving");
    setTimeout(() => {
      window.location.href = url.href;
    }, 180);
  });

  // ---------- Direction-Aware Slide Deck Engine ----------
  function initSlideDeck(deck) {
    const panels = Array.from(deck.querySelectorAll(".slide-panel"));
    if (panels.length <= 1) return;

    const dots = Array.from(deck.querySelectorAll(".slide-dot-btn"));
    const prevBtn = deck.querySelector("[data-slide-prev]");
    const nextBtn = deck.querySelector("[data-slide-next]");
    const gateBtns = Array.from(deck.querySelectorAll("[data-slide-target]"));
    let activeIdx = Math.max(0, panels.findIndex((p) => p.classList.contains("is-active")));
    let isAnimating = false;
    const autoMs = Number(deck.getAttribute("data-autoplay-ms") || 0);
    let autoTimer = null;

    function syncIndicators(idx) {
      dots.forEach((d, i) => {
        d.classList.toggle("active", i === idx);
        d.setAttribute("aria-selected", i === idx ? "true" : "false");
      });
      gateBtns.forEach((b) => {
        const target = Number(b.getAttribute("data-slide-target"));
        b.classList.toggle("active", target === idx);
      });
    }

    function goToSlide(nextIdx, forcedDir) {
      if (isAnimating || nextIdx === activeIdx || nextIdx < 0 || nextIdx >= panels.length) return;
      isAnimating = true;
      const direction = forcedDir || (nextIdx > activeIdx ? "next" : "prev");
      const current = panels[activeIdx];
      const upcoming = panels[nextIdx];

      panels.forEach((p) => {
        p.classList.remove("enter-from-right", "enter-from-left", "leave-to-left", "leave-to-right");
      });

      // Prepare upcoming off-screen in the incoming direction
      upcoming.classList.add(direction === "next" ? "enter-from-right" : "enter-from-left");
      void upcoming.offsetWidth; // Force layout reflow before transitioning

      current.classList.remove("is-active");
      current.classList.add(direction === "next" ? "leave-to-left" : "leave-to-right");

      upcoming.classList.remove("enter-from-right", "enter-from-left");
      upcoming.classList.add("is-active");

      activeIdx = nextIdx;
      syncIndicators(activeIdx);

      setTimeout(() => {
        current.classList.remove("leave-to-left", "leave-to-right");
        isAnimating = false;
      }, 480);
    }

    if (prevBtn) {
      prevBtn.addEventListener("click", () => {
        goToSlide((activeIdx - 1 + panels.length) % panels.length, "prev");
      });
    }
    if (nextBtn) {
      nextBtn.addEventListener("click", () => {
        goToSlide((activeIdx + 1) % panels.length, "next");
      });
    }
    dots.forEach((dot, idx) => {
      dot.addEventListener("click", () => goToSlide(idx));
    });
    gateBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = Number(btn.getAttribute("data-slide-target"));
        goToSlide(target);
      });
    });

    // Touch swipe support
    let touchStartX = null;
    deck.addEventListener("touchstart", (e) => {
      touchStartX = e.changedTouches[0].clientX;
    }, { passive: true });
    deck.addEventListener("touchend", (e) => {
      if (touchStartX === null) return;
      const dx = e.changedTouches[0].clientX - touchStartX;
      touchStartX = null;
      if (Math.abs(dx) > 42) {
        if (dx < 0) goToSlide((activeIdx + 1) % panels.length, "next");
        else goToSlide((activeIdx - 1 + panels.length) % panels.length, "prev");
      }
    }, { passive: true });

    // Optional autoplay with pause on hover/focus
    function startAuto() {
      if (!autoMs) return;
      stopAuto();
      autoTimer = setInterval(() => {
        goToSlide((activeIdx + 1) % panels.length, "next");
      }, autoMs);
    }
    function stopAuto() {
      if (autoTimer) {
        clearInterval(autoTimer);
        autoTimer = null;
      }
    }
    if (autoMs) {
      deck.addEventListener("mouseenter", stopAuto);
      deck.addEventListener("mouseleave", startAuto);
      deck.addEventListener("focusin", stopAuto);
      deck.addEventListener("focusout", startAuto);
      startAuto();
    }
    syncIndicators(activeIdx);
  }

  document.querySelectorAll("[data-slide-deck]").forEach(initSlideDeck);

  // ---------- Live SSE + Polling Fallback ----------
  function setConnectionState(state, message, serverTime) {
    const dot = document.getElementById("live-dot");
    const label = document.getElementById("live-status-text");
    const updatedEl = document.getElementById("live-last-updated");
    const banner = document.getElementById("disconnected-banner");
    const bannerMsg = document.getElementById("disconnected-reason");

    if (dot) {
      dot.classList.remove("stale", "offline");
      if (state === "stale") dot.classList.add("stale");
      if (state === "offline") dot.classList.add("offline");
    }
    if (label) label.textContent = message;
    if (updatedEl && serverTime) {
      updatedEl.textContent = `Last update: ${formatLocalTime(serverTime)} (UTC: ${serverTime})`;
    }
    if (banner) {
      if (state === "offline" || state === "stale") {
        banner.classList.add("visible");
        if (bannerMsg) {
          bannerMsg.textContent =
            state === "offline"
              ? "Disconnected from EventSync server. Live attendance counts may be stale; reconnecting automatically..."
              : "Live stream delayed; polling fallback active to keep counts synchronized.";
        }
      } else {
        banner.classList.remove("visible");
      }
    }
  }

  function updateSeatDots(container, checkedCount, maxSeats) {
    if (!container) return;
    const capDisplay = Math.min(maxSeats, 40);
    const ratio = maxSeats > 0 ? checkedCount / maxSeats : 0;
    const filled = Math.min(capDisplay, Math.round(ratio * capDisplay));
    let html = "";
    for (let i = 0; i < capDisplay; i++) {
      html += `<span class="seat-dot ${i < filled ? "occupied" : "free"}" title="Seat ${i + 1}"></span>`;
    }
    if (maxSeats > 40) {
      html += `<span class="mono" style="font-size:0.74rem;color:var(--text-muted);margin-left:4px;">+${maxSeats - 40} seats</span>`;
    }
    container.innerHTML = html;
  }

  function updateDashboardDOM(summary) {
    if (!summary || !summary.totals) return;

    const totalsMap = {
      "kpi-total-checked": summary.totals.total_checked_in,
      "kpi-total-capacity": summary.totals.total_capacity,
      "kpi-remaining-seats": summary.totals.remaining_seats,
      "kpi-occupancy-pct": `${summary.totals.occupancy_pct}%`,
      "kpi-total-sessions": summary.totals.total_sessions,
    };

    Object.entries(totalsMap).forEach(([id, val]) => {
      const el = document.getElementById(id);
      if (el) el.textContent = val;
    });

    const reconcileEl = document.getElementById("kpi-reconcile-badge");
    if (reconcileEl) {
      reconcileEl.textContent = summary.totals.reconciled
        ? `Reconciled (${summary.totals.stored_unique_checkins} unique)`
        : "Reconciliation Warning";
    }

    if (Array.isArray(summary.sessions)) {
      summary.sessions.forEach((ses) => {
        const countEl = document.getElementById(`ses-count-${ses.id}`);
        const remEl = document.getElementById(`ses-rem-${ses.id}`);
        const barEl = document.getElementById(`ses-bar-${ses.id}`);
        const pctEl = document.getElementById(`ses-pct-${ses.id}`);
        const statusEl = document.getElementById(`ses-status-${ses.id}`);
        const ringEl = document.getElementById(`ses-ring-${ses.id}`);
        const ringTextEl = document.getElementById(`ses-ring-pct-${ses.id}`);
        const dotsEl = document.getElementById(`ses-dots-${ses.id}`);

        if (countEl) countEl.textContent = `${ses.checked_in_count} / ${ses.max_seats}`;
        if (remEl) remEl.textContent = `${ses.remaining_seats} seats left`;
        if (pctEl) pctEl.textContent = `${ses.occupancy_pct}%`;
        if (barEl) barEl.style.width = `${Math.min(100, ses.occupancy_pct)}%`;
        if (statusEl) {
          statusEl.textContent = ses.status;
          statusEl.className = `badge badge-${ses.status.toLowerCase()}`;
        }
        if (ringEl) {
          const r = 44;
          const circ = 2 * Math.PI * r;
          const offset = circ - (Math.min(100, ses.occupancy_pct) / 100) * circ;
          ringEl.style.strokeDasharray = String(circ);
          ringEl.style.strokeDashoffset = String(offset);
        }
        if (ringTextEl) ringTextEl.textContent = `${Math.round(ses.occupancy_pct)}%`;
        if (dotsEl) updateSeatDots(dotsEl, ses.checked_in_count, ses.max_seats);
      });
    }

    const recentBody = document.getElementById("recent-checkins-body");
    if (recentBody && Array.isArray(summary.recent_checkins)) {
      if (summary.recent_checkins.length === 0) {
        recentBody.innerHTML =
          '<tr><td colspan="5" style="text-align:center;color:var(--text-muted);">No check-ins recorded yet.</td></tr>';
      } else {
        recentBody.innerHTML = summary.recent_checkins
          .map(
            (ch) => `
          <tr>
            <td class="mono"><strong>${escapeHtml(ch.checkin_code)}</strong></td>
            <td><span class="badge badge-gold">${escapeHtml(ch.session_code)}</span> ${escapeHtml(ch.session_title)}</td>
            <td><strong>${escapeHtml(ch.student_alias)}</strong> <span class="mono" style="font-size:0.78rem;color:var(--text-muted);">(${escapeHtml(ch.participant_code)})</span></td>
            <td>${escapeHtml(ch.kiosk_label)}</td>
            <td class="mono" style="font-size:0.8rem;">${escapeHtml(ch.checked_in_at)}</td>
          </tr>`
          )
          .join("");
      }
    }
  }

  const liveRoot = document.querySelector("[data-live-enabled='true']");
  if (liveRoot) {
    let eventSource = null;
    let pollTimer = null;
    let simulatedOffline = false;
    let lastSuccessMs = Date.now();
    const params = new URLSearchParams(window.location.search);
    const querySuffix = params.toString() ? `?${params.toString()}` : "";

    async function pollSummary() {
      if (simulatedOffline || !navigator.onLine) {
        setConnectionState("offline", "Disconnected (Offline)");
        return;
      }
      try {
        const res = await fetch(`/api/live/summary${querySuffix}`, { credentials: "same-origin" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        lastSuccessMs = Date.now();
        updateDashboardDOM(data);
        setConnectionState("connected", "Live Connected (Polling)", data.server_time);
      } catch (_err) {
        setConnectionState("offline", "Disconnected — Retrying...");
      }
    }

    function startSSE() {
      if (simulatedOffline || !navigator.onLine) {
        setConnectionState("offline", "Disconnected (Offline)");
        return;
      }
      if (eventSource) eventSource.close();
      eventSource = new EventSource(`/api/stream/live${querySuffix}`);
      eventSource.addEventListener("summary", (evt) => {
        if (simulatedOffline) return;
        try {
          const data = JSON.parse(evt.data);
          lastSuccessMs = Date.now();
          updateDashboardDOM(data);
          setConnectionState("connected", "Live Connected (SSE)", data.server_time);
          if (pollTimer) {
            clearInterval(pollTimer);
            pollTimer = null;
          }
        } catch (_err) {}
      });

      eventSource.onerror = () => {
        if (simulatedOffline) return;
        setConnectionState("stale", "Stream Interrupted — Polling Fallback");
        if (eventSource) {
          eventSource.close();
          eventSource = null;
        }
        if (!pollTimer) {
          pollSummary();
          pollTimer = setInterval(pollSummary, 3000);
        }
      };
    }

    setInterval(() => {
      if (simulatedOffline) return;
      const ageSec = (Date.now() - lastSuccessMs) / 1000;
      if (ageSec > 10 && ageSec <= 20) {
        setConnectionState("stale", `Stale (${Math.floor(ageSec)}s since last update)`);
      } else if (ageSec > 20) {
        setConnectionState("offline", "Disconnected (Server Unreachable)");
      }
    }, 2500);

    window.addEventListener("online", () => { if (!simulatedOffline) startSSE(); });
    window.addEventListener("offline", () => { setConnectionState("offline", "Browser Offline"); });

    const toggleOfflineBtn = document.getElementById("toggle-offline-btn");
    if (toggleOfflineBtn) {
      toggleOfflineBtn.addEventListener("click", () => {
        simulatedOffline = !simulatedOffline;
        if (simulatedOffline) {
          if (eventSource) eventSource.close();
          if (pollTimer) clearInterval(pollTimer);
          setConnectionState("offline", "Simulated Offline Mode");
          toggleOfflineBtn.textContent = "Restore Live Connection";
        } else {
          toggleOfflineBtn.textContent = "Simulate Disconnect";
          startSSE();
        }
      });
    }

    startSSE();
  }

  // ---------- Kiosk AJAX Check-In Form with Idempotency Key ----------
  const kioskForm = document.getElementById("kiosk-checkin-form");
  if (kioskForm) {
    const idemInput = document.getElementById("idempotency_key");
    const submitBtn = document.getElementById("kiosk-submit-btn");
    const resultCard = document.getElementById("kiosk-result-card");
    const retryBtn = document.getElementById("kiosk-retry-btn");
    let lastPayload = null;

    if (idemInput && !idemInput.value) idemInput.value = generateUUID();

    async function submitCheckin(payload) {
      if (submitBtn) submitBtn.disabled = true;
      try {
        const res = await fetch("/api/checkin", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
          credentials: "same-origin",
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        lastPayload = payload;

        if (resultCard) {
          const isOk = res.ok;
          resultCard.style.display = "block";
          resultCard.className = `alert-box ${isOk ? "alert-success" : "alert-error"}`;
          if (isOk) {
            const replayBadge = data.idempotent_replay ? " [IDEMPOTENT REPLAY — NO DOUBLE COUNT]" : "";
            resultCard.innerHTML = `
              <strong>CHECK-IN ACCEPTED${replayBadge}</strong><br>
              <span>${escapeHtml(data.student_alias)} (${escapeHtml(data.participant_code)}) → ${escapeHtml(data.session_code)}</span><br>
              <span class="mono" style="font-size:0.82rem;">Receipt: ${escapeHtml(data.checkin_code)} | Capacity: ${data.checked_in_count}/${data.max_seats} | Kiosk: ${escapeHtml(data.kiosk_label)}</span>
            `;
            document.getElementById("code_or_token").value = "";
            if (idemInput) idemInput.value = generateUUID();
          } else {
            resultCard.innerHTML = `
              <strong>CHECK-IN REJECTED (${escapeHtml(data.code || res.status)})</strong><br>
              <span>${escapeHtml(data.error)}</span>
            `;
            if (idemInput) idemInput.value = generateUUID();
          }
        }
      } catch (_err) {
        if (resultCard) {
          resultCard.style.display = "block";
          resultCard.className = "alert-box alert-error";
          resultCard.textContent = "Network error while submitting check-in. You may safely retry with the same idempotency key.";
        }
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    }

    kioskForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const payload = {
        session_id: Number(document.getElementById("session_id").value),
        code_or_token: document.getElementById("code_or_token").value.trim(),
        kiosk_label: document.getElementById("kiosk_label").value.trim() || "Kiosk-Main",
        idempotency_key: (idemInput && idemInput.value) || generateUUID(),
      };
      submitCheckin(payload);
    });

    if (retryBtn) {
      retryBtn.addEventListener("click", () => {
        if (!lastPayload) return;
        submitCheckin(lastPayload);
      });
    }
  }

  // ---------- Live Token Expiry Countdowns & Countdown Rings ----------
  function refreshCountdowns() {
    const nodes = document.querySelectorAll("[data-expires-at]");
    const now = Date.now();
    nodes.forEach((node) => {
      const exp = new Date(node.getAttribute("data-expires-at")).getTime();
      if (Number.isNaN(exp)) return;
      const diffSec = Math.floor((exp - now) / 1000);
      if (diffSec > 0) {
        const mins = Math.floor(diffSec / 60);
        const secs = diffSec % 60;
        node.textContent = `Expires in ${mins}m ${String(secs).padStart(2, "0")}s`;
        node.className = "badge badge-open mono";
      } else {
        node.textContent = `Expired ${Math.abs(diffSec)}s ago`;
        node.className = "badge badge-rejected mono";
      }
    });
  }

  if (document.querySelector("[data-expires-at]")) {
    refreshCountdowns();
    setInterval(refreshCountdowns, 1000);
  }

  // ---------- Royal Dark Mode Toggle ----------
  const themeBtn = document.getElementById("theme-toggle-btn");
  function syncThemeLabel() {
    if (!themeBtn) return;
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    const label = themeBtn.querySelector(".theme-toggle-label");
    if (label) label.textContent = isDark ? "Light" : "Dark";
    themeBtn.setAttribute("aria-pressed", isDark ? "true" : "false");
  }
  if (themeBtn) {
    syncThemeLabel();
    themeBtn.addEventListener("click", () => {
      const currentlyDark = document.documentElement.getAttribute("data-theme") === "dark";
      const nextTheme = currentlyDark ? "light" : "dark";
      if (nextTheme === "dark") {
        document.documentElement.setAttribute("data-theme", "dark");
      } else {
        document.documentElement.removeAttribute("data-theme");
      }
      try {
        localStorage.setItem("eventsync-theme", nextTheme);
      } catch (_e) {}
      syncThemeLabel();
    });
  }
})();
