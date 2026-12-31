(() => {
  const SERVICE_OPTIONS = [
    "Haircut",
    "Beard Trim",
    "Hair Spa",
    "Head Massage",
    "Threading",
    "Facial",
    "Cleanup",
    "Blow Dry",
    "Detan",
    "Manicure",
    "Pedicure",
    "Hair Color",
  ];

  const PIE_COLORS = ["#063b22", "#04a856", "#0d6a3b", "#18854f", "#38b976", "#032616"];

  const VIEW_TITLES = {
    report: "Sales Report",
    checkin: "Reception Check-In",
    clients: "Clients",
    offers: "Offers",
    schedulers: "Schedulers",
    transactions: "Transactions",
    campaigns: "AI Campaigns",
    support: "Support Chat",
    knowledge: "Knowledge Base",
    settings: "Settings",
  };

  const state = {
    activeView: "report",
    summary: null,
    clients: [],
    visits: [],
    offers: [],
    promoOffers: [],
    pendingOffers: [],
    approvedOffers: [],
    schedulerSettings: null,
    headerImageStatus: null,
    knowledgeInfo: null,
    selectedServices: new Set(),
    pendingBannerDataUrl: null,
    pendingBannerFilename: null,
    activeThreadId: null,
    threadPendingOffers: [],
    draftDecisions: {},
    chatHistory: {},
  };

  const $ = (id) => document.getElementById(id);

  // -------------------------------------------------------------------------
  // Utilities
  // -------------------------------------------------------------------------

  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function formatCurrency(amount) {
    const num = Number(amount || 0);
    return `₹${num.toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
  }

  function formatDateShort(iso) {
    if (!iso) return "Never";
    const parsed = new Date(iso);
    if (Number.isNaN(parsed.getTime())) return iso;
    return parsed.toLocaleDateString("en-IN", {
      day: "numeric",
      month: "short",
      year: "numeric",
    });
  }

  function formatDateTimeShort(iso) {
    if (!iso) return "Not scheduled";
    const normalized = String(iso).includes("T") ? iso : `${String(iso).replace(" ", "T")}Z`;
    const parsed = new Date(normalized);
    if (Number.isNaN(parsed.getTime())) return iso;
    return parsed.toLocaleString("en-IN", {
      day: "numeric",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function formatTodayHeader() {
    const now = new Date();
    const day = now.getDate();
    const suffix =
      day % 10 === 1 && day !== 11
        ? "st"
        : day % 10 === 2 && day !== 12
        ? "nd"
        : day % 10 === 3 && day !== 13
        ? "rd"
        : "th";
    const weekday = now.toLocaleDateString("en-US", { weekday: "long" });
    const month = now.toLocaleDateString("en-US", { month: "long" });
    return `${weekday}, ${month} ${day}${suffix} ${now.getFullYear()}`;
  }

  function parseServices(raw) {
    if (Array.isArray(raw)) return raw;
    if (!raw) return [];
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) return parsed;
    } catch (_) {
      // fall through
    }
    return String(raw)
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
  }

  let toastTimer = null;
  function showToast(message, isError = false) {
    const el = $("toast");
    el.textContent = message;
    el.classList.toggle("error", isError);
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  async function api(url, options = {}) {
    const response = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await response.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch (_) {
      data = { detail: text };
    }
    if (!response.ok) {
      if (response.status === 401 && !url.startsWith("/auth/")) {
        showAuthOverlay(false);
      }
      throw new Error((data && data.detail) || `Request failed (${response.status})`);
    }
    return data;
  }

  // -------------------------------------------------------------------------
  // Admin Authentication (Login / First-Time Setup / Logout)
  // -------------------------------------------------------------------------

  let authNeedsSetup = false;

  function showAuthOverlay(needsSetup) {
    authNeedsSetup = Boolean(needsSetup);
    $("authError").classList.add("hidden");
    $("authConfirmWrap").classList.toggle("hidden", !authNeedsSetup);
    $("authPasswordConfirm").required = authNeedsSetup;
    $("authPassword").minLength = authNeedsSetup ? 8 : 1;
    $("authPassword").autocomplete = authNeedsSetup ? "new-password" : "current-password";
    $("authTitle").textContent = authNeedsSetup ? "Create Admin Account" : "Udang Salon Admin";
    $("authSubtitle").textContent = authNeedsSetup
      ? "First-time setup — choose a strong admin password (min 8 chars)"
      : "Sign in to manage clients, offers & WhatsApp automation";
    $("authSubmitBtn").textContent = authNeedsSetup ? "Create Account & Sign In" : "Sign In";
    $("authOverlay").classList.remove("hidden");
    $("authUsername").focus();
  }

  function hideAuthOverlay(username) {
    $("authOverlay").classList.add("hidden");
    if (username && $("headerAdminName")) {
      $("headerAdminName").textContent = username;
    }
  }

  async function bootAuth() {
    try {
      const status = await api("/auth/status");
      if (status.authenticated) {
        hideAuthOverlay(status.username);
        await loadAllData();
      } else {
        showAuthOverlay(status.needs_setup);
      }
    } catch (err) {
      showAuthOverlay(false);
      $("authError").textContent = `Could not check auth status: ${err.message}`;
      $("authError").classList.remove("hidden");
    }
  }

  async function handleAuthSubmit(e) {
    e.preventDefault();
    const errEl = $("authError");
    errEl.classList.add("hidden");
    const username = $("authUsername").value.trim();
    const password = $("authPassword").value;

    if (authNeedsSetup) {
      const confirm = $("authPasswordConfirm").value;
      if (password.length < 8) {
        errEl.textContent = "Password must be at least 8 characters.";
        errEl.classList.remove("hidden");
        return;
      }
      if (password !== confirm) {
        errEl.textContent = "Passwords do not match.";
        errEl.classList.remove("hidden");
        return;
      }
    }

    const btn = $("authSubmitBtn");
    btn.disabled = true;
    try {
      const endpoint = authNeedsSetup ? "/auth/setup" : "/auth/login";
      const res = await api(endpoint, {
        method: "POST",
        body: JSON.stringify({ username, password }),
      });
      $("authForm").reset();
      hideAuthOverlay(res.username);
      showToast(`Signed in as ${res.username}.`);
      await loadAllData();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
    }
  }

  async function handleLogout() {
    try {
      await api("/auth/logout", { method: "POST" });
    } catch (_) {
      // always show login overlay
    }
    showAuthOverlay(false);
    showToast("Signed out.");
  }

  async function handleChangePassword(e) {
    e.preventDefault();
    const btn = $("cpSaveBtn");
    btn.disabled = true;
    try {
      await api("/auth/change-password", {
        method: "POST",
        body: JSON.stringify({
          current_password: $("cpCurrent").value,
          new_password: $("cpNew").value,
        }),
      });
      $("changePasswordForm").reset();
      showToast("Password updated!");
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  // -------------------------------------------------------------------------
  // Navigation
  // -------------------------------------------------------------------------

  function switchView(viewName) {
    state.activeView = viewName;
    document.querySelectorAll(".view").forEach((section) => {
      section.classList.toggle("active", section.id === `view-${viewName}`);
    });
    document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewName);
    });
    $("pageTitle").textContent = VIEW_TITLES[viewName] || "Salon Report";
    closeMobileSidebar();

    if (viewName === "settings") {
      checkHealth();
    }
  }

  function closeMobileSidebar() {
    $("sidebar").classList.remove("open");
    $("sidebarBackdrop").classList.remove("open");
  }

  // -------------------------------------------------------------------------
  // Data Loading
  // -------------------------------------------------------------------------

  async function loadAllData() {
    try {
      const [summary, clients, visits, offers, pendingOffers, approvedOffers, schedSettings, headerStatus, promoOffers, knowledgeInfo] =
        await Promise.all([
          api("/dashboard/summary"),
          api("/clients"),
          api("/visits"),
          api("/offers"),
          api("/offers/pending"),
          api("/offers/approved-unsent"),
          api("/scheduler/settings"),
          api("/campaigns/header-image"),
          api("/promo-offers"),
          api("/knowledge/documents"),
        ]);

      state.summary = summary;
      state.clients = clients;
      state.visits = visits;
      state.offers = offers;
      state.promoOffers = promoOffers;
      state.pendingOffers = pendingOffers;
      state.approvedOffers = approvedOffers;
      state.schedulerSettings = schedSettings;
      state.headerImageStatus = headerStatus;
      state.knowledgeInfo = knowledgeInfo;

      renderReport();
      renderClients();
      renderTransactions();
      renderPromoOffers();
      renderKnowledgeBase();
      renderSchedulerSettings();
      renderHeaderImageStatus();
      renderCampaigns();
      renderSupportCustomerOptions();
      initDemoQrPanel();
      updateBadges();
    } catch (err) {
      showToast(`Failed to load salon data: ${err.message}`, true);
    }
  }

  function updateBadges() {
    const pendingCount = state.pendingOffers.length;
    const badge = $("navPendingBadge");
    badge.textContent = String(pendingCount);
    badge.classList.toggle("hidden", pendingCount === 0);

    const pendingThanks = state.summary?.kpis?.pending_thank_yous || 0;
    $("headerAlertDot").classList.toggle("hidden", pendingCount === 0 && pendingThanks === 0);

    renderSchedulersView();
  }

  function renderSchedulersView() {
    const grid = $("schedulersPageGrid");
    const navBadge = $("navActiveSchedBadge");
    const s = state.summary?.scheduler || state.schedulerSettings;
    if (!grid || !s) return;

    const offerActive = Boolean(s.campaign_job_active || s.enabled);
    const tyActive = Boolean(s.thank_you_job_active || s.thank_you_enabled);
    const activePromoJobs = (state.promoOffers || []).filter((o) => o.job_active || (o.enabled && !o.is_expired));
    const activeCount = (offerActive ? 1 : 0) + (tyActive ? 1 : 0) + activePromoJobs.length;

    if (navBadge) {
      navBadge.textContent = String(activeCount);
      navBadge.classList.toggle("hidden", activeCount === 0);
    }

    const activeOffersBadge = $("navActiveOffersBadge");
    if (activeOffersBadge) {
      const liveOffersCount = (state.promoOffers || []).filter((o) => o.enabled && !o.is_expired).length;
      activeOffersBadge.textContent = String(liveOffersCount);
      activeOffersBadge.classList.toggle("hidden", liveOffersCount === 0);
    }

    const jobs = [
      {
        type: "offer",
        title: "Offer Campaign Scheduler",
        active: offerActive,
        formId: "settingsOfferForm",
        meta: [
          ["Interval", `${s.interval_minutes ?? 1440}m`],
          ["Cooldown", `${s.cooldown_days ?? 14}d`],
          ["Target", s.cutoff_date_override ? formatDateShort(s.cutoff_date_override) : `>${s.inactive_days ?? 30}d inactive`],
          ["Mode", s.offer_mode === "text" ? "Normal Text" : (s.effective_offer_template_name || "salon_custom_offer")],
          ["Next run", offerActive ? formatDateTimeShort(s.campaign_next_run_at) : "Paused"],
          ["Personalization", s.offer_use_ai ? "AI Draft" : "Fixed Text"],
        ],
        summary: s.last_run_at
          ? `Last run ${formatDateTimeShort(s.last_run_at)} — ${s.last_run_summary || ""}`
          : "Last run: Never",
      },
      {
        type: "thank_you",
        title: "New-Client / Thank-You Scheduler",
        active: tyActive,
        formId: "thankYouSettingsForm",
        meta: [
          ["Delay after visit", `${s.thank_you_delay_minutes ?? 45}m`],
          ["Check every", `${s.thank_you_check_interval_minutes ?? 5}m`],
          ["Audience", s.thank_you_new_clients_only ? "New clients only" : "All opted-in visits"],
          ["Mode", s.thank_you_wa_template_name || "Normal Text"],
          ["Next run", tyActive ? formatDateTimeShort(s.thank_you_next_run_at) : "Paused"],
          ["Pending visits", String(state.summary?.kpis?.pending_thank_yous ?? 0)],
        ],
        summary: s.thank_you_last_run_at
          ? `Last run ${formatDateTimeShort(s.thank_you_last_run_at)} — ${s.thank_you_last_run_summary || ""}`
          : "Last run: Never",
      },
    ];

    grid.innerHTML = jobs
      .map(
        (job) => `
        <div class="sched-status-card">
          <div class="sched-status-head">
            <strong>${escapeHtml(job.title)}</strong>
            <span class="status-badge ${job.active ? "green" : "amber"}">${job.active ? "Running" : "Paused"}</span>
          </div>
          <div class="sched-meta">
            ${job.meta.map(([k, v]) => `<span>${escapeHtml(k)}: <strong>${escapeHtml(v)}</strong></span>`).join("")}
          </div>
          <p class="sched-summary">${escapeHtml(job.summary)}</p>
          <div class="offer-card-actions" style="margin-top:6px;">
            <button type="button" class="btn-secondary-sm" data-sched-edit="${job.formId}">Edit</button>
            <button type="button" class="btn-primary-sm" data-sched-run="${job.type}">Run Now</button>
            ${
              job.active
                ? `<button type="button" class="btn-secondary-sm" data-sched-stop="${job.type}">Stop</button>`
                : `<button type="button" class="btn-primary-sm" data-sched-start="${job.type}">Resume</button>`
            }
            <button type="button" class="btn-danger-sm" data-sched-delete="${job.type}">Delete</button>
          </div>
        </div>`
      )
      .join("");

    grid.querySelectorAll("[data-sched-start]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const jobType = btn.dataset.schedStart;
        btn.disabled = true;
        try {
          await api(`/scheduler/${jobType}/start`, { method: "POST" });
          showToast(`${jobType === "offer" ? "Offer Campaign" : "Thank-You"} scheduler resumed.`);
          await loadAllData();
        } catch (err) {
          showToast(err.message, true);
        } finally {
          btn.disabled = false;
        }
      });
    });

    grid.querySelectorAll("[data-sched-edit]").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchView("settings");
        const target = $(btn.dataset.schedEdit);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "center" });
      });
    });

    grid.querySelectorAll("[data-sched-run]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.dataset.schedRun === "offer") {
          handleRunSchedulerNow(btn);
        } else {
          handleRunThankYouNow();
        }
      });
    });

    grid.querySelectorAll("[data-sched-stop]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const jobType = btn.dataset.schedStop;
        btn.disabled = true;
        try {
          await api(`/scheduler/${jobType}/stop`, { method: "POST" });
          showToast(`${jobType === "offer" ? "Offer Campaign" : "Thank-You"} scheduler stopped.`);
          await loadAllData();
        } catch (err) {
          showToast(err.message, true);
        } finally {
          btn.disabled = false;
        }
      });
    });

    grid.querySelectorAll("[data-sched-delete]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const jobType = btn.dataset.schedDelete;
        btn.disabled = true;
        try {
          await api(`/scheduler/${jobType}`, { method: "DELETE" });
          showToast(`${jobType === "offer" ? "Offer Campaign" : "Thank-You"} scheduler deleted & reset.`);
          await loadAllData();
        } catch (err) {
          showToast(err.message, true);
        } finally {
          btn.disabled = false;
        }
      });
    });

    // Append active/configured promo offer scheduler cards
    const promoHtml = (state.promoOffers || [])
      .filter((o) => !o.is_expired)
      .map(
        (o) => `
        <div class="sched-status-card">
          <div class="sched-status-head">
            <strong>Offer: ${escapeHtml(o.title)}</strong>
            <span class="status-badge ${o.enabled ? "green" : "amber"}">${o.enabled ? "Running" : "Paused"}</span>
          </div>
          <div class="sched-meta">
            <span>Interval: <strong>${o.interval_minutes}m</strong></span>
            <span>Cooldown: <strong>${o.cooldown_days}d</strong></span>
            <span>Sent: <strong>${o.send_count || 0}</strong></span>
            <span>Expires: <strong>${o.expires_at ? formatDateTimeShort(o.expires_at) : "Never"}</strong></span>
            <span>Next run: <strong>${o.enabled ? formatDateTimeShort(o.next_run_at) : "Paused"}</strong></span>
            <span>Audience: <strong>${o.inactive_days > 0 ? `>${o.inactive_days}d inactive` : "All opted-in"}</strong></span>
          </div>
          <p class="sched-summary">${o.last_run_at ? `Last run ${formatDateTimeShort(o.last_run_at)} — ${escapeHtml(o.last_run_summary || "")}` : "Last run: Never"}</p>
          <div class="offer-card-actions" style="margin-top:6px;">
            <button type="button" class="btn-secondary-sm" data-view-offers-jump="1">View Offer</button>
            <button type="button" class="btn-primary-sm" data-po-send="${o.id}">Send Now</button>
            ${
              o.enabled
                ? `<button type="button" class="btn-secondary-sm" data-po-stop="${o.id}">Stop</button>`
                : `<button type="button" class="btn-primary-sm" data-po-start="${o.id}">Resume</button>`
            }
            <button type="button" class="btn-danger-sm" data-po-delete="${o.id}">Delete</button>
          </div>
        </div>`
      )
      .join("");
    if (promoHtml) {
      grid.insertAdjacentHTML("beforeend", promoHtml);
      bindPromoOfferCardActions(grid);
      grid.querySelectorAll("[data-view-offers-jump]").forEach((btn) => {
        btn.addEventListener("click", () => switchView("offers"));
      });
    }
  }

  // -------------------------------------------------------------------------
  // Promo Offers (Banner, Auto-Expiry, Interval & Support Chat Visibility)
  // -------------------------------------------------------------------------

  function renderPromoOffers() {
    const grid = $("promoOffersGrid");
    if (!grid) return;

    const offers = state.promoOffers || [];
    if (!offers.length) {
      grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">No promotional offers created yet. Create your first offer above!</div>`;
      return;
    }

    grid.innerHTML = offers
      .map((o) => {
        const statusLabel = o.is_expired ? "Expired" : o.enabled ? "Active" : "Paused";
        const statusClass = o.is_expired ? "red" : o.enabled ? "green" : "amber";
        const bannerHtml = o.preview_url
          ? `<img src="${escapeHtml(o.preview_url)}" alt="${escapeHtml(o.title)}" />`
          : `<span>No Offer Banner</span>`;
        return `
          <div class="promo-offer-card">
            <div class="promo-offer-banner">${bannerHtml}</div>
            <div class="promo-offer-body">
              <div class="sched-status-head">
                <strong>${escapeHtml(o.title)}</strong>
                <span class="status-badge ${statusClass}">${statusLabel}</span>
              </div>
              ${o.discount_label ? `<div><span class="trend-pill positive">${escapeHtml(o.discount_label)}</span></div>` : ""}
              <p>${escapeHtml(o.description)}</p>
              <div class="sched-meta">
                <span>Interval: <strong>${o.interval_minutes}m</strong></span>
                <span>Sent: <strong>${o.send_count || 0}</strong></span>
                <span>Cooldown: <strong>${o.cooldown_days}d</strong></span>
                <span>Expires: <strong>${o.expires_at ? formatDateTimeShort(o.expires_at) : "Never"}</strong></span>
                <span>Audience: <strong>${o.inactive_days > 0 ? `>${o.inactive_days}d inactive` : "All opted-in"}</strong></span>
                <span>Mode: <strong>${o.use_ai ? "AI Personal" : "Fixed Text"}</strong></span>
              </div>
              ${o.last_run_at ? `<p class="sched-summary">Last run ${formatDateTimeShort(o.last_run_at)} — ${escapeHtml(o.last_run_summary || "")}</p>` : ""}
              <div class="offer-card-actions" style="margin-top:auto;padding-top:6px;">
                ${!o.is_expired ? `<button type="button" class="btn-primary-sm" data-po-send="${o.id}">Send Now</button>` : ""}
                ${
                  o.is_expired
                    ? ""
                    : o.enabled
                    ? `<button type="button" class="btn-secondary-sm" data-po-stop="${o.id}">Stop</button>`
                    : `<button type="button" class="btn-primary-sm" data-po-start="${o.id}">Resume</button>`
                }
                <button type="button" class="btn-danger-sm" data-po-delete="${o.id}">Delete</button>
              </div>
            </div>
          </div>`;
      })
      .join("");

    bindPromoOfferCardActions(grid);
  }

  function bindPromoOfferCardActions(container) {
    container.querySelectorAll("[data-po-send]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.poSend;
        btn.disabled = true;
        btn.textContent = "Sending...";
        const alert = $("poAlert");
        try {
          const res = await api(`/promo-offers/${id}/send-now`, { method: "POST" });
          const errors = (res.details || [])
            .filter((d) => d.error)
            .map((d) => `${d.phone}: ${d.error}`);
          if (res.failed_count && errors.length && alert) {
            alert.textContent = `${res.summary} — ${errors.join(" | ")}`;
            alert.className = "alert-banner";
          } else if (alert) {
            alert.textContent = res.summary || "Offer sent!";
            alert.className = "alert-banner success";
          }
          showToast(res.summary || "Offer run finished.", Boolean(res.failed_count));
          await loadAllData();
        } catch (err) {
          showToast(err.message, true);
        } finally {
          btn.disabled = false;
          btn.textContent = "Send Now";
        }
      });
    });

    container.querySelectorAll("[data-po-stop]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api(`/promo-offers/${btn.dataset.poStop}/stop`, { method: "POST" });
          showToast("Offer paused.");
          await loadAllData();
        } catch (err) {
          showToast(err.message, true);
        } finally {
          btn.disabled = false;
        }
      });
    });

    container.querySelectorAll("[data-po-start]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api(`/promo-offers/${btn.dataset.poStart}/start`, { method: "POST" });
          showToast("Offer resumed.");
          await loadAllData();
        } catch (err) {
          showToast(err.message, true);
        } finally {
          btn.disabled = false;
        }
      });
    });

    container.querySelectorAll("[data-po-delete]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api(`/promo-offers/${btn.dataset.poDelete}`, { method: "DELETE" });
          showToast("Offer deleted.");
          await loadAllData();
        } catch (err) {
          showToast(err.message, true);
        } finally {
          btn.disabled = false;
        }
      });
    });
  }

  function clearPendingOfferBanner() {
    state.pendingBannerDataUrl = null;
    state.pendingBannerFilename = null;
    $("poBannerPreview").innerHTML = `<span>No Banner</span>`;
    $("poClearBannerBtn").classList.add("hidden");
    $("poBannerFileInput").value = "";
  }

  async function handleOfferBannerSelected(e) {
    const file = e.target.files?.[0];
    if (!file) return;
    if (!["image/jpeg", "image/png"].includes(file.type)) {
      showToast("Banner must be JPG or PNG.", true);
      e.target.value = "";
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      showToast("Banner must be 5 MB or smaller.", true);
      e.target.value = "";
      return;
    }
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error("Could not read banner file."));
      reader.readAsDataURL(file);
    });
    state.pendingBannerDataUrl = dataUrl;
    state.pendingBannerFilename = file.name;
    $("poBannerPreview").innerHTML = `<img src="${dataUrl}" alt="Banner preview" />`;
    $("poClearBannerBtn").classList.remove("hidden");
  }

  async function handleCreatePromoOffer(e) {
    e.preventDefault();
    const rawExpiry = $("poExpiresAt").value;
    const payload = {
      title: $("poTitle").value.trim(),
      discount_label: $("poDiscount").value.trim() || null,
      description: $("poDescription").value.trim(),
      expires_at: rawExpiry ? `${rawExpiry}:00` : null,
      interval_minutes: Number($("poInterval").value),
      cooldown_days: Number($("poCooldown").value),
      inactive_days: Number($("poInactiveDays").value),
      banner_image_url: $("poBannerUrl").value.trim() || null,
      banner_filename: state.pendingBannerFilename,
      banner_data_url: state.pendingBannerDataUrl,
      use_ai: $("poUseAi").checked,
      enabled: $("poEnabled").checked,
    };

    const btn = $("poSubmitBtn");
    const alert = $("poAlert");
    btn.disabled = true;
    btn.textContent = "Saving...";
    try {
      const created = await api("/promo-offers", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      $("promoOfferForm").reset();
      $("poInterval").value = 1440;
      $("poCooldown").value = 14;
      $("poInactiveDays").value = 0;
      $("poUseAi").checked = true;
      $("poEnabled").checked = true;
      clearPendingOfferBanner();

      if (created.banner_upload_warning) {
        alert.textContent = `Offer created, but Meta banner upload had an issue: ${created.banner_upload_warning}`;
        alert.className = "alert-banner";
        showToast("Offer created (banner upload warning).", true);
      } else {
        alert.textContent = `Offer "${created.title}" created and active!`;
        alert.className = "alert-banner success";
        showToast(`Offer "${created.title}" created!`);
      }
      await loadAllData();
    } catch (err) {
      alert.textContent = err.message;
      alert.className = "alert-banner";
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Create Offer";
    }
  }

  // -------------------------------------------------------------------------
  // Report View & SVG Charts
  // -------------------------------------------------------------------------

  function renderReport() {
    if (!state.summary) return;
    const { kpis, client_insights: insights } = state.summary;

    $("kpiRevenue").textContent = formatCurrency(kpis.total_revenue);
    $("kpiRevenuePill").textContent = `${insights.upi_pct}% UPI`;
    $("kpiRevenueSub").innerHTML = `Avg ticket<br />${formatCurrency(kpis.avg_ticket)}`;

    $("kpiVisits").textContent = kpis.total_visits.toLocaleString("en-IN");
    $("kpiVisitsPill").textContent = `${insights.repeat_pct}% repeat`;
    $("kpiVisitsSub").innerHTML = `Thank-yous<br />${kpis.pending_thank_yous} pending`;

    const optedOut = Math.max(0, kpis.total_clients - kpis.opted_in_clients);
    $("kpiClients").textContent = kpis.total_clients.toLocaleString("en-IN");
    const clientsPill = $("kpiClientsPill");
    clientsPill.textContent = optedOut > 0 ? `${optedOut} opted out` : "100% opted in";
    clientsPill.className = `trend-pill ${optedOut > 0 ? "negative" : "positive"}`;
    $("kpiClientsSub").innerHTML = `WhatsApp<br />${kpis.opted_in_clients} opted in`;

    $("kpiServices").textContent = kpis.total_services_sold.toLocaleString("en-IN");
    $("kpiServicesPill").textContent = `${state.summary.service_stats.length} types`;
    $("kpiServicesSub").innerHTML = `AI Offers<br />${kpis.pending_offers} pending`;

    renderHabitsChart();
    renderServicePie();
    renderClientInsights();
    renderDashboardScheduler();
  }

  function renderDashboardScheduler() {
    const grid = $("dashSchedulerGrid");
    const s = state.summary?.scheduler || state.schedulerSettings;
    if (!grid || !s) return;

    const offerActive = Boolean(s.campaign_job_active || s.enabled);
    const tyActive = Boolean(s.thank_you_job_active || s.thank_you_enabled);
    const offerCutoff = s.cutoff_date_override
      ? formatDateShort(s.cutoff_date_override)
      : `>${s.inactive_days ?? 30}d inactive`;
    const offerModeLabel = s.offer_mode === "text" ? "Normal Text" : `Template (${s.effective_offer_template_name || "salon_custom_offer"})`;
    const tyAudience = s.thank_you_new_clients_only ? "New clients only" : "All opted-in visits";

    grid.innerHTML = `
      <div class="sched-status-card">
        <div class="sched-status-head">
          <strong>Offer Campaign Scheduler</strong>
          <span class="status-badge ${offerActive ? "green" : "amber"}">${offerActive ? "Running" : "Paused"}</span>
        </div>
        <div class="sched-meta">
          <span>Interval: <strong>${s.interval_minutes ?? 1440}m</strong></span>
          <span>Cooldown: <strong>${s.cooldown_days ?? 14}d</strong></span>
          <span>Target: <strong>${escapeHtml(offerCutoff)}</strong></span>
          <span>Mode: <strong>${escapeHtml(offerModeLabel)}</strong></span>
          <span>Next run: <strong>${offerActive ? formatDateTimeShort(s.campaign_next_run_at) : "Paused"}</strong></span>
          <span>Personalization: <strong>${s.offer_use_ai ? "AI Draft" : "Fixed Text"}</strong></span>
        </div>
        <p class="sched-summary">${s.last_run_at ? `Last run ${formatDateTimeShort(s.last_run_at)} — ${escapeHtml(s.last_run_summary || "")}` : "Last run: Never"}</p>
      </div>
      <div class="sched-status-card">
        <div class="sched-status-head">
          <strong>New-Client / Thank-You Scheduler</strong>
          <span class="status-badge ${tyActive ? "green" : "amber"}">${tyActive ? "Running" : "Paused"}</span>
        </div>
        <div class="sched-meta">
          <span>Delay after visit: <strong>${s.thank_you_delay_minutes ?? 45}m</strong></span>
          <span>Check every: <strong>${s.thank_you_check_interval_minutes ?? 5}m</strong></span>
          <span>Audience: <strong>${escapeHtml(tyAudience)}</strong></span>
          <span>Mode: <strong>${s.thank_you_wa_template_name ? escapeHtml(s.thank_you_wa_template_name) : "Normal Text"}</strong></span>
          <span>Next run: <strong>${tyActive ? formatDateTimeShort(s.thank_you_next_run_at) : "Paused"}</strong></span>
          <span>Pending visits: <strong>${state.summary?.kpis?.pending_thank_yous ?? 0}</strong></span>
        </div>
        <p class="sched-summary">${s.thank_you_last_run_at ? `Last run ${formatDateTimeShort(s.thank_you_last_run_at)} — ${escapeHtml(s.thank_you_last_run_summary || "")}` : "Last run: Never"}</p>
      </div>
    `;
  }

  function renderHabitsChart() {
    const svg = $("habitsChartSvg");
    const tooltip = $("habitsTooltip");
    const legend = $("habitsLegend");
    const mode = $("habitsModeSelect").value;
    const data = state.summary?.monthly_habits || [];

    if (!data.length) {
      legend.innerHTML = "";
      svg.innerHTML = `<text x="320" y="120" text-anchor="middle" fill="#7c8781" font-size="14">No visit data recorded yet</text>`;
      return;
    }

    const isUpiCash = mode === "upi_cash";
    const seriesA = {
      label: isUpiCash ? "UPI (₹)" : "Visits (scaled)",
      color: "#05b65b",
      values: data.map((d) => (isUpiCash ? d.upi_amount : d.visits)),
      raw: data.map((d) => (isUpiCash ? formatCurrency(d.upi_amount) : `${d.visits} visit(s)`)),
    };
    const seriesB = {
      label: isUpiCash ? "Cash (₹)" : "Revenue (₹)",
      color: "#063b22",
      values: data.map((d) => (isUpiCash ? d.cash_amount : d.revenue)),
      raw: data.map((d) =>
        isUpiCash ? formatCurrency(d.cash_amount) : formatCurrency(d.revenue)
      ),
    };

    legend.innerHTML = `
      <span class="legend-item"><span class="legend-dot" style="background:${seriesA.color}"></span>${seriesA.label}</span>
      <span class="legend-item"><span class="legend-dot" style="background:${seriesB.color}"></span>${seriesB.label}</span>
    `;

    const maxA = Math.max(...seriesA.values, 1);
    const maxB = Math.max(...seriesB.values, 1);
    const yMax = isUpiCash ? Math.max(maxA, maxB) : maxB;
    const niceMax = Math.ceil(yMax / 500) * 500 || 500;

    const W = 640;
    const H = 236;
    const padLeft = 56;
    const padRight = 18;
    const padTop = 18;
    const padBottom = 38;
    const chartW = W - padLeft - padRight;
    const chartH = H - padTop - padBottom;

    let grid = "";
    const steps = 4;
    for (let i = 0; i <= steps; i++) {
      const val = (niceMax / steps) * i;
      const y = padTop + chartH - (val / niceMax) * chartH;
      const label = val >= 1000 ? `₹${(val / 1000).toFixed(val % 1000 === 0 ? 0 : 1)}k` : `₹${val}`;
      grid += `<text x="${padLeft - 12}" y="${y + 4}" text-anchor="end" font-size="11" fill="#89948e" font-weight="600">${label}</text>`;
      grid += `<line x1="${padLeft}" y1="${y}" x2="${W - padRight}" y2="${y}" stroke="#f1f4f2" stroke-width="1"/>`;
    }

    const slotW = chartW / data.length;
    const barW = Math.min(20, slotW * 0.24);
    const gap = 8;

    let bars = "";
    data.forEach((d, idx) => {
      const centerX = padLeft + slotW * idx + slotW / 2;
      const normA = isUpiCash ? seriesA.values[idx] / niceMax : seriesA.values[idx] / maxA;
      const normB = seriesB.values[idx] / niceMax;

      const hA = Math.max(seriesA.values[idx] > 0 ? 12 : 0, normA * (isUpiCash ? chartH : chartH * 0.85));
      const hB = Math.max(seriesB.values[idx] > 0 ? 12 : 0, normB * chartH);

      const xA = centerX - barW - gap / 2;
      const yA = padTop + chartH - hA;
      const xB = centerX + gap / 2;
      const yB = padTop + chartH - hB;

      bars += `
        <rect class="habit-bar" x="${xA}" y="${yA}" width="${barW}" height="${hA}" rx="${barW / 2}"
          fill="${seriesA.color}" data-tip="${escapeHtml(`${d.label} · ${seriesA.label}: ${seriesA.raw[idx]}`)}" />
        <rect class="habit-bar" x="${xB}" y="${yB}" width="${barW}" height="${hB}" rx="${barW / 2}"
          fill="${seriesB.color}" data-tip="${escapeHtml(`${d.label} · ${seriesB.label}: ${seriesB.raw[idx]}`)}" />
        <text x="${centerX}" y="${H - 12}" text-anchor="middle" font-size="11.5" fill="#7c8781" font-weight="600">${escapeHtml(d.label)}</text>
      `;
    });

    svg.innerHTML = grid + bars;

    svg.querySelectorAll(".habit-bar").forEach((bar) => {
      bar.addEventListener("mousemove", (e) => {
        const rect = $("habitsChartWrap").getBoundingClientRect();
        tooltip.textContent = bar.dataset.tip;
        tooltip.style.left = `${e.clientX - rect.left}px`;
        tooltip.style.top = `${e.clientY - rect.top}px`;
        tooltip.classList.remove("hidden");
      });
      bar.addEventListener("mouseleave", () => tooltip.classList.add("hidden"));
    });
  }

  function renderServicePie() {
    const svg = $("servicePieSvg");
    const tooltip = $("pieTooltip");
    const list = $("serviceStatList");
    const stats = state.summary?.service_stats || [];

    if (!stats.length) {
      svg.innerHTML = `<circle cx="120" cy="120" r="95" fill="rgba(6,59,34,0.18)"/><text x="120" y="125" text-anchor="middle" fill="#102419" font-size="13" font-weight="600">No services yet</text>`;
      list.innerHTML = `<div class="empty-state">Record a visit to see top services.</div>`;
      return;
    }

    const total = stats.reduce((acc, s) => acc + s.count, 0);
    const cx = 120;
    const cy = 120;
    const r = 98;
    let startAngle = -Math.PI * 0.15;

    const slices = stats.slice(0, 5);
    const remainder = stats.slice(5).reduce((acc, s) => acc + s.count, 0);
    if (remainder > 0) {
      slices.push({
        service: "Other",
        count: remainder,
        share_pct: Math.round((remainder / total) * 1000) / 10,
      });
    }

    let paths = "";
    slices.forEach((slice, idx) => {
      const fraction = slice.count / total;
      const angle = fraction * Math.PI * 2;
      const endAngle = startAngle + angle;
      const color = PIE_COLORS[idx % PIE_COLORS.length];

      if (slices.length === 1) {
        paths += `<circle class="pie-slice" cx="${cx}" cy="${cy}" r="${r}" fill="${color}"
          data-tip="${escapeHtml(`${slice.service}: ${slice.count} (${slice.share_pct}%)`)}" />`;
      } else {
        const x1 = cx + r * Math.cos(startAngle);
        const y1 = cy + r * Math.sin(startAngle);
        const x2 = cx + r * Math.cos(endAngle);
        const y2 = cy + r * Math.sin(endAngle);
        const largeArc = angle > Math.PI ? 1 : 0;
        const d = `M ${cx} ${cy} L ${x1} ${y1} A ${r} ${r} 0 ${largeArc} 1 ${x2} ${y2} Z`;
        paths += `<path class="pie-slice" d="${d}" fill="${color}" stroke="#c9dcd0" stroke-width="2.2"
          data-tip="${escapeHtml(`${slice.service}: ${slice.count} (${slice.share_pct}%)`)}" />`;
      }
      startAngle = endAngle;
    });

    svg.innerHTML = paths;
    svg.querySelectorAll(".pie-slice").forEach((el) => {
      el.addEventListener("mousemove", (e) => {
        const rect = $("servicePieWrap").getBoundingClientRect();
        tooltip.textContent = el.dataset.tip;
        tooltip.style.left = `${e.clientX - rect.left}px`;
        tooltip.style.top = `${e.clientY - rect.top}px`;
        tooltip.classList.remove("hidden");
      });
      el.addEventListener("mouseleave", () => tooltip.classList.add("hidden"));
    });

    list.innerHTML = stats
      .slice(0, 3)
      .map((s, idx) => {
        const pillClass = idx === 2 && stats.length >= 3 ? "negative" : "positive";
        return `
          <div class="service-stat-row">
            <span class="service-stat-name">${escapeHtml(s.service)}</span>
            <span class="service-stat-count">${s.count}</span>
            <span class="trend-pill ${pillClass}">${s.share_pct}%</span>
          </div>
        `;
      })
      .join("");
  }

  function renderClientInsights() {
    const ins = state.summary?.client_insights;
    if (!ins) return;

    const bubbles = [
      { cx: 66, cy: 76, r: 44, fill: "#063b22", pct: `${ins.opted_in_pct}%`, label: "Opted In" },
      { cx: 112, cy: 52, r: 22, fill: "#08bf63", pct: `${ins.repeat_pct}%`, label: "Repeat" },
      { cx: 126, cy: 92, r: 34, fill: "#0c6d3e", pct: `${ins.active_pct}%`, label: "Active" },
      { cx: 88, cy: 124, r: 24, fill: "#06a455", pct: `${ins.upi_pct}%`, label: "UPI" },
    ];

    $("insightsBubbleSvg").innerHTML = bubbles
      .map(
        (b) => `
        <g>
          <circle cx="${b.cx}" cy="${b.cy}" r="${b.r}" fill="${b.fill}" stroke="rgba(255,255,255,0.22)" stroke-width="1.5">
            <title>${b.label}: ${b.pct}</title>
          </circle>
          <text x="${b.cx}" y="${b.cy + 4}" text-anchor="middle" fill="#ffffff" font-size="${b.r >= 34 ? 14 : 10.5}" font-weight="800">${b.pct}</text>
        </g>`
      )
      .join("");

    const rows = [
      { label: "Opted In", pct: ins.opted_in_pct, badge: "W", bg: "#063b22" },
      { label: "Male", pct: ins.male_pct, badge: "M", bg: "#0c6d3e" },
      { label: "Female", pct: ins.female_pct, badge: "F", bg: "#05a656" },
      { label: "UPI Paid", pct: ins.upi_pct, badge: "₹", bg: "#14b86a" },
    ];

    $("insightsBars").innerHTML = rows
      .map(
        (row) => `
        <div class="insight-bar-row">
          <div class="insight-icon" style="background:${row.bg}">${row.badge}</div>
          <div class="insight-bar-meta">
            <div class="insight-bar-head">
              <span>${row.label}</span>
              <span>${row.pct}%</span>
            </div>
            <div class="progress-track">
              <div class="progress-fill" style="width:${row.pct}%"></div>
            </div>
          </div>
        </div>`
      )
      .join("");
  }

  // -------------------------------------------------------------------------
  // Check-In Form
  // -------------------------------------------------------------------------

  function renderServiceChips() {
    const container = $("serviceChips");
    const allOptions = Array.from(new Set([...SERVICE_OPTIONS, ...state.selectedServices]));
    container.innerHTML = allOptions
      .map(
        (svc) => `
        <button type="button" class="service-chip ${state.selectedServices.has(svc) ? "selected" : ""}" data-service="${escapeHtml(svc)}">
          ${escapeHtml(svc)}
        </button>`
      )
      .join("");

    container.querySelectorAll(".service-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const svc = btn.dataset.service;
        if (state.selectedServices.has(svc)) {
          state.selectedServices.delete(svc);
        } else {
          state.selectedServices.add(svc);
        }
        renderServiceChips();
        updateCheckinSummary();
      });
    });
  }

  function updateCheckinSummary() {
    const name = $("ciName").value.trim() || $("ciPhone").value.trim() || "—";
    const services = Array.from(state.selectedServices);
    const payment = document.querySelector('input[name="ciPayment"]:checked')?.value || "UPI";
    const amount = Number($("ciAmount").value || 0);

    $("sumClient").textContent = name;
    $("sumServices").textContent = services.length ? services.join(", ") : "None selected";
    $("sumPayment").textContent = payment;
    $("sumTotal").textContent = formatCurrency(amount);
  }

  async function lookupClientForCheckin() {
    const phone = $("ciPhone").value.trim();
    const hint = $("ciLookupHint");
    if (!phone) {
      hint.textContent = "";
      return;
    }
    try {
      const client = await api(`/clients/${encodeURIComponent(phone)}`);
      $("ciName").value = client.name || "";
      $("ciEmail").value = client.email || "";
      $("ciGender").value = (client.gender || "").toLowerCase();
      $("ciConsent").checked = Boolean(client.consent);
      hint.textContent = `Returning client (${client.visit_count} prior visit${client.visit_count === 1 ? "" : "s"}).`;
      updateCheckinSummary();
    } catch (_) {
      hint.textContent = "New client — profile will be created on submit.";
    }
  }

  async function handleCheckinSubmit(e) {
    e.preventDefault();
    const services = Array.from(state.selectedServices);
    if (!services.length) {
      showToast("Please select at least one service.", true);
      return;
    }

    const payload = {
      phone: $("ciPhone").value.trim(),
      name: $("ciName").value.trim(),
      services,
      total_amount: Number($("ciAmount").value),
      payment_method: document.querySelector('input[name="ciPayment"]:checked')?.value || "UPI",
      email: $("ciEmail").value.trim() || null,
      gender: $("ciGender").value || null,
      consent: $("ciConsent").checked,
    };

    const btn = $("ciSubmitBtn");
    btn.disabled = true;
    try {
      const res = await api("/visits", { method: "POST", body: JSON.stringify(payload) });
      showToast(`Visit #${res.visit_id} recorded for ${payload.name}!`);
      resetCheckinForm();
      await loadAllData();
    } catch (err) {
      showToast(`Error recording visit: ${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  }

  function resetCheckinForm() {
    $("checkinForm").reset();
    $("ciConsent").checked = true;
    $("ciLookupHint").textContent = "";
    state.selectedServices.clear();
    renderServiceChips();
    updateCheckinSummary();
  }

  // -------------------------------------------------------------------------
  // Clients & Visit Modal
  // -------------------------------------------------------------------------

  function renderClients() {
    const query = ($("clientsFilterInput").value || "").trim().toLowerCase();
    const filtered = state.clients.filter((c) => {
      if (!query) return true;
      return (
        (c.name || "").toLowerCase().includes(query) ||
        (c.phone || "").toLowerCase().includes(query) ||
        (c.email || "").toLowerCase().includes(query)
      );
    });

    const tbody = $("clientsTableBody");
    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="7"><div class="empty-state">No clients match your search.</div></td></tr>`;
      return;
    }

    tbody.innerHTML = filtered
      .map(
        (c) => `
        <tr class="clickable-row" data-client-id="${c.id}">
          <td><strong>${escapeHtml(c.name)}</strong><br /><small style="color:#6c7670">${escapeHtml(c.email || "No email")}</small></td>
          <td>${escapeHtml(c.phone)}</td>
          <td style="text-transform:capitalize">${escapeHtml(c.gender || "—")}</td>
          <td><strong>${c.visit_count || 0}</strong></td>
          <td>${formatDateShort(c.last_visit_at)}</td>
          <td><span class="status-badge ${c.consent ? "green" : "red"}">${c.consent ? "Opted In" : "Opted Out"}</span></td>
          <td>
            <div class="offer-card-actions">
              <button type="button" class="btn-secondary-sm" data-open-client="${c.id}">History</button>
              <button type="button" class="btn-danger-sm" data-delete-client="${c.id}" data-client-name="${escapeHtml(c.name)}">Delete</button>
            </div>
          </td>
        </tr>`
      )
      .join("");

    tbody.querySelectorAll("[data-client-id]").forEach((row) => {
      row.addEventListener("click", () => openClientModal(Number(row.dataset.clientId)));
    });

    tbody.querySelectorAll("[data-delete-client]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        openDeleteModal(Number(btn.dataset.deleteClient), btn.dataset.clientName);
      });
    });
  }

  let pendingDeleteClient = null;

  function openDeleteModal(clientId, name) {
    pendingDeleteClient = { clientId, name };
    $("deleteModalBody").textContent = `Are you sure you want to delete "${name}"? All of their visits and offer messages will also be permanently removed.`;
    $("deleteModalBackdrop").classList.remove("hidden");
  }

  function closeDeleteModal() {
    pendingDeleteClient = null;
    $("deleteModalBackdrop").classList.add("hidden");
  }

  async function openClientModal(clientId) {
    const client = state.clients.find((c) => c.id === clientId);
    if (!client) return;
    $("modalClientName").textContent = client.name;
    $("modalClientMeta").textContent = `${client.phone} · ${client.visit_count || 0} visit(s) · ${client.consent ? "Opted in" : "Opted out"}`;
    $("modalVisitsBody").innerHTML = `<tr><td colspan="5">Loading visits...</td></tr>`;
    $("clientModalBackdrop").classList.remove("hidden");

    try {
      const visits = await api(`/clients/${clientId}/visits`);
      if (!visits.length) {
        $("modalVisitsBody").innerHTML = `<tr><td colspan="5"><div class="empty-state">No visits recorded yet.</div></td></tr>`;
        return;
      }
      $("modalVisitsBody").innerHTML = visits
        .map((v) => {
          const svcs = parseServices(v.services);
          const tyClass = v.thank_you_status === "sent" ? "green" : v.thank_you_status === "opted_out" ? "red" : "amber";
          return `
            <tr>
              <td>${formatDateShort(v.visit_date)}</td>
              <td><div class="mini-chips">${svcs.map((s) => `<span class="mini-chip">${escapeHtml(s)}</span>`).join("")}</div></td>
              <td><strong>${formatCurrency(v.total_amount)}</strong></td>
              <td><span class="status-badge dark">${escapeHtml(v.payment_method)}</span></td>
              <td><span class="status-badge ${tyClass}">${escapeHtml(v.thank_you_status)}</span></td>
            </tr>`;
        })
        .join("");
    } catch (err) {
      $("modalVisitsBody").innerHTML = `<tr><td colspan="5">${escapeHtml(err.message)}</td></tr>`;
    }
  }

  // -------------------------------------------------------------------------
  // Transactions / Visits
  // -------------------------------------------------------------------------

  function renderTransactions() {
    const paymentFilter = $("txPaymentFilter").value;
    const filtered = state.visits.filter((v) =>
      paymentFilter === "all" ? true : (v.payment_method || "").toUpperCase() === paymentFilter.toUpperCase()
    );

    const tbody = $("transactionsTableBody");
    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="7"><div class="empty-state">No transactions found.</div></td></tr>`;
      return;
    }

    tbody.innerHTML = filtered
      .map((v) => {
        const svcs = v.services_list || parseServices(v.services);
        const tyClass = v.thank_you_status === "sent" ? "green" : v.thank_you_status === "opted_out" ? "red" : "amber";
        const actionBtn =
          v.thank_you_status === "pending"
            ? `<button type="button" class="btn-secondary-sm" data-mark-thankyou="${v.id}">Mark Sent</button>`
            : `<span style="font-size:0.76rem;color:#8c9690">—</span>`;
        return `
          <tr>
            <td>${formatDateShort(v.visit_date)}</td>
            <td><strong>${escapeHtml(v.client_name)}</strong><br /><small style="color:#6c7670">${escapeHtml(v.client_phone)}</small></td>
            <td><div class="mini-chips">${svcs.map((s) => `<span class="mini-chip">${escapeHtml(s)}</span>`).join("")}</div></td>
            <td><strong>${formatCurrency(v.total_amount)}</strong></td>
            <td><span class="status-badge dark">${escapeHtml(v.payment_method)}</span></td>
            <td><span class="status-badge ${tyClass}">${escapeHtml(v.thank_you_status)}</span></td>
            <td>${actionBtn}</td>
          </tr>`;
      })
      .join("");

    tbody.querySelectorAll("[data-mark-thankyou]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/visits/${btn.dataset.markThankyou}/thank-you-status`, {
            method: "PATCH",
            body: JSON.stringify({ status: "sent" }),
          });
          showToast("Thank-you status marked as sent.");
          await loadAllData();
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });
  }

  // -------------------------------------------------------------------------
  // Auto-Scheduler & Sent Messages Log
  // -------------------------------------------------------------------------

  function renderSchedulerSettings() {
    const s = state.schedulerSettings;
    if (!s) return;

    // AI Campaigns tab quick card
    $("schedEnabled").checked = Boolean(s.enabled);
    $("schedInterval").value = s.interval_minutes ?? 1440;
    $("schedInactiveDays").value = s.inactive_days ?? 30;
    $("schedCooldownDays").value = s.cooldown_days ?? 14;
    $("schedMaxVisits").value = s.max_visits_per_client ?? 3;
    $("schedCutoffOverride").value = s.cutoff_date_override
      ? String(s.cutoff_date_override).slice(0, 16)
      : "";

    const tag = $("schedStatusTag");
    tag.textContent = s.enabled ? `Active (every ${s.interval_minutes}m)` : "Paused";
    $("schedLastRunNote").textContent = s.last_run_at
      ? `Last run: ${formatDateTimeShort(s.last_run_at)} — ${s.last_run_summary || ""}`
      : "Last run: Never";

    // Settings tab: Post-Visit / New-Client Thank-You card
    $("tyEnabled").checked = Boolean(s.thank_you_enabled);
    $("tyNewClientsOnly").checked = Boolean(s.thank_you_new_clients_only);
    $("tyDelayMinutes").value = s.thank_you_delay_minutes ?? 45;
    $("tyCheckInterval").value = s.thank_you_check_interval_minutes ?? 5;
    $("tyGoogleReviewUrl").value = s.thank_you_google_review_url || s.effective_google_review_url || "";
    $("tyInstagramUrl").value = s.thank_you_instagram_url || s.effective_instagram_url || "";
    $("tyWaTemplateName").value = s.thank_you_wa_template_name || "";
    $("tyWaTemplateLang").value = s.thank_you_wa_template_lang || "en";
    $("tyMessageTemplate").value = s.effective_thank_you_message || "";
    $("tyStatusTag").textContent = s.thank_you_enabled
      ? `Running (delay ${s.thank_you_delay_minutes ?? 45}m)`
      : "Paused";
    $("tyRunMeta").textContent = s.thank_you_last_run_at
      ? `Last run: ${formatDateTimeShort(s.thank_you_last_run_at)} — ${s.thank_you_last_run_summary || ""}`
      : s.thank_you_enabled && s.thank_you_next_run_at
      ? `Next run: ${formatDateTimeShort(s.thank_you_next_run_at)}`
      : "Last run: Never";

    // Settings tab: Automated Offer Campaign card
    $("setOfferEnabled").checked = Boolean(s.enabled);
    $("setOfferUseAi").checked = s.offer_use_ai !== 0;
    $("setOfferInterval").value = s.interval_minutes ?? 1440;
    $("setOfferInactiveDays").value = s.inactive_days ?? 30;
    $("setOfferCooldownDays").value = s.cooldown_days ?? 14;
    $("setOfferMaxVisits").value = s.max_visits_per_client ?? 3;
    $("setOfferCutoffOverride").value = s.cutoff_date_override
      ? String(s.cutoff_date_override).slice(0, 16)
      : "";
    $("setOfferMode").value = s.offer_mode === "text" ? "text" : "template";
    $("setOfferTemplateName").value = s.offer_wa_template_name || "";
    $("setOfferTemplateLang").value = s.offer_wa_template_lang || "en";
    $("setOfferSystemPrompt").value = s.effective_offer_system_prompt || "";
    $("setOfferFallbackMessage").value = s.effective_offer_fallback_message || "";
    $("settingsOfferStatusTag").textContent = s.enabled
      ? `Running (every ${s.interval_minutes}m)`
      : "Paused";
    $("setOfferRunMeta").textContent = s.last_run_at
      ? `Last run: ${formatDateTimeShort(s.last_run_at)} — ${s.last_run_summary || ""}`
      : s.enabled && s.campaign_next_run_at
      ? `Next run: ${formatDateTimeShort(s.campaign_next_run_at)}`
      : "Last run: Never";
  }

  async function handleSaveScheduler(e) {
    e.preventDefault();
    const rawOverride = $("schedCutoffOverride").value;
    const payload = {
      enabled: $("schedEnabled").checked,
      interval_minutes: Number($("schedInterval").value),
      inactive_days: Number($("schedInactiveDays").value),
      cutoff_date_override: rawOverride ? `${rawOverride}:00` : null,
      cooldown_days: Number($("schedCooldownDays").value),
      max_visits_per_client: Number($("schedMaxVisits").value),
    };
    const btn = $("schedSaveBtn");
    btn.disabled = true;
    try {
      await api("/scheduler/settings", { method: "PUT", body: JSON.stringify(payload) });
      showToast("Scheduler settings saved.");
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  async function handleSaveSettingsOffer(e) {
    e.preventDefault();
    const rawOverride = $("setOfferCutoffOverride").value;
    const payload = {
      enabled: $("setOfferEnabled").checked,
      interval_minutes: Number($("setOfferInterval").value),
      inactive_days: Number($("setOfferInactiveDays").value),
      cutoff_date_override: rawOverride ? `${rawOverride}:00` : null,
      cooldown_days: Number($("setOfferCooldownDays").value),
      max_visits_per_client: Number($("setOfferMaxVisits").value),
      offer_mode: $("setOfferMode").value,
      offer_wa_template_name: $("setOfferTemplateName").value.trim(),
      offer_wa_template_lang: $("setOfferTemplateLang").value.trim() || "en",
      offer_use_ai: $("setOfferUseAi").checked,
      offer_system_prompt: $("setOfferSystemPrompt").value.trim(),
      offer_fallback_message: $("setOfferFallbackMessage").value.trim(),
    };
    const btn = $("setOfferSaveBtn");
    btn.disabled = true;
    try {
      await api("/scheduler/settings", { method: "PUT", body: JSON.stringify(payload) });
      showToast("Automated offer settings saved.");
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  async function handleSaveThankYouSettings(e) {
    e.preventDefault();
    const payload = {
      thank_you_enabled: $("tyEnabled").checked,
      thank_you_delay_minutes: Number($("tyDelayMinutes").value),
      thank_you_check_interval_minutes: Number($("tyCheckInterval").value),
      thank_you_new_clients_only: $("tyNewClientsOnly").checked,
      thank_you_google_review_url: $("tyGoogleReviewUrl").value.trim() || null,
      thank_you_instagram_url: $("tyInstagramUrl").value.trim() || null,
      thank_you_wa_template_name: $("tyWaTemplateName").value.trim() || null,
      thank_you_wa_template_lang: $("tyWaTemplateLang").value.trim() || "en",
      thank_you_message_template: $("tyMessageTemplate").value.trim() || null,
    };
    const btn = $("tySaveBtn");
    btn.disabled = true;
    try {
      await api("/scheduler/thank-you-settings", { method: "PUT", body: JSON.stringify(payload) });
      showToast("Thank-you automation settings saved.");
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  async function handleRunThankYouNow() {
    const btn = $("tyRunNowBtn");
    btn.disabled = true;
    btn.textContent = "Sending...";
    try {
      const res = await api("/scheduler/run-thank-you-now", { method: "POST" });
      showToast(res.summary || "Thank-you check completed.", Boolean(res.failed_count));
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Send Due Now";
    }
  }

  async function handleRunSchedulerNow(triggerBtn = $("schedRunNowBtn")) {
    const btn = triggerBtn;
    const origLabel = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Running...";
    try {
      const res = await api("/scheduler/run-now", { method: "POST" });
      showToast(res.summary || "Scheduler run completed.", Boolean(res.failed_count));
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = origLabel;
    }
  }

  // -------------------------------------------------------------------------
  // AI Campaigns (Human-in-the-Loop)
  // -------------------------------------------------------------------------

  function renderCampaigns() {
    const alert = $("campaignAlert");
    const threadTag = $("campaignThreadTag");
    threadTag.textContent = state.activeThreadId
      ? `Paused thread: ${state.activeThreadId}`
      : "No active thread";

    const reviewList =
      state.activeThreadId && state.threadPendingOffers.length
        ? state.threadPendingOffers
        : state.pendingOffers;

    const pendingContainer = $("pendingOffersList");
    const submitBtn = $("submitApprovalsBtn");

    if (!reviewList.length) {
      pendingContainer.innerHTML = `<div class="empty-state">No pending offers waiting for approval.</div>`;
      submitBtn.classList.add("hidden");
    } else {
      submitBtn.classList.remove("hidden");
      pendingContainer.innerHTML = reviewList
        .map((offer) => {
          const client = state.clients.find((c) => c.id === offer.client_id);
          const choice = state.draftDecisions[offer.id] || "";
          return `
            <div class="offer-card">
              <div class="offer-card-head">
                <strong>${escapeHtml(client ? client.name : `Client #${offer.client_id}`)}</strong>
                <span class="status-badge amber">Offer #${offer.id}</span>
              </div>
              <p>${escapeHtml(offer.message_text)}</p>
              <div class="offer-card-actions">
                <button type="button" class="decision-btn ${choice === "approved" ? "active-approve" : ""}"
                  data-offer-decision="approved" data-offer-id="${offer.id}">Approve</button>
                <button type="button" class="decision-btn ${choice === "rejected" ? "active-reject" : ""}"
                  data-offer-decision="rejected" data-offer-id="${offer.id}">Reject</button>
              </div>
            </div>`;
        })
        .join("");

      pendingContainer.querySelectorAll("[data-offer-decision]").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.draftDecisions[Number(btn.dataset.offerId)] = btn.dataset.offerDecision;
          renderCampaigns();
        });
      });
    }

    const approvedContainer = $("approvedOffersList");
    const sendBatchBtn = $("sendApprovedBatchBtn");
    sendBatchBtn.classList.toggle("hidden", !state.approvedOffers.length);
    if (!state.approvedOffers.length) {
      approvedContainer.innerHTML = `<div class="empty-state">No approved unsent offers ready right now.</div>`;
    } else {
      approvedContainer.innerHTML = state.approvedOffers
        .map(
          (o) => `
          <div class="offer-card">
            <div class="offer-card-head">
              <strong>${escapeHtml(o.name)} (${escapeHtml(o.phone)})</strong>
              <span class="status-badge green">Approved</span>
            </div>
            <p>${escapeHtml(o.message_text)}</p>
            <div class="offer-card-actions">
              <button type="button" class="btn-primary-sm" data-mark-offer-sent="${o.message_id}">Mark Sent</button>
              <button type="button" class="btn-danger-sm" data-remove-offer="${o.message_id}">Remove</button>
            </div>
          </div>`
        )
        .join("");

      approvedContainer.querySelectorAll("[data-mark-offer-sent]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            await api(`/offers/${btn.dataset.markOfferSent}/mark-sent`, { method: "POST" });
            showToast("Offer marked as sent.");
            await loadAllData();
          } catch (err) {
            showToast(err.message, true);
          }
        });
      });

      approvedContainer.querySelectorAll("[data-remove-offer]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            await api(`/offers/${btn.dataset.removeOffer}`, { method: "DELETE" });
            showToast("Offer removed.");
            await loadAllData();
          } catch (err) {
            showToast(err.message, true);
          }
        });
      });
    }

    const sentBody = $("sentMessagesTableBody");
    const sentOffers = state.offers.filter((o) => Boolean(o.sent_at));
    if (!sentOffers.length) {
      sentBody.innerHTML = `<tr><td colspan="4"><div class="empty-state">No messages have been sent yet.</div></td></tr>`;
    } else {
      sentBody.innerHTML = sentOffers
        .map(
          (o) => `
          <tr>
            <td>#${o.id}</td>
            <td><strong>${escapeHtml(o.client_name)}</strong><br /><small style="color:#6c7670">${escapeHtml(o.client_phone)}</small></td>
            <td style="max-width:420px">${escapeHtml(o.message_text)}</td>
            <td>${formatDateShort(o.sent_at)}</td>
          </tr>`
        )
        .join("");
    }

    const allBody = $("allOffersTableBody");
    if (!state.offers.length) {
      allBody.innerHTML = `<tr><td colspan="5"><div class="empty-state">No offer history yet.</div></td></tr>`;
    } else {
      allBody.innerHTML = state.offers
        .map((o) => {
          const cls =
            o.approval_status === "approved"
              ? "green"
              : o.approval_status === "rejected"
              ? "red"
              : "amber";
          return `
            <tr>
              <td>#${o.id}</td>
              <td><strong>${escapeHtml(o.client_name)}</strong><br /><small style="color:#6c7670">${escapeHtml(o.client_phone)}</small></td>
              <td style="max-width:380px">${escapeHtml(o.message_text)}</td>
              <td><span class="status-badge ${cls}">${escapeHtml(o.approval_status)}</span></td>
              <td>${o.sent_at ? formatDateShort(o.sent_at) : "—"}</td>
            </tr>`;
        })
        .join("");
    }

    if (!alert.dataset.keep) {
      alert.classList.add("hidden");
    }
  }

  async function handleDraftCampaign(e) {
    e.preventDefault();
    const raw = $("campaignCutoff").value;
    const cutoff = raw.length === 16 ? `${raw}:00` : raw;
    const btn = $("draftCampaignBtn");
    const alert = $("campaignAlert");
    alert.classList.add("hidden");
    alert.dataset.keep = "";
    btn.disabled = true;
    btn.textContent = "Drafting...";

    try {
      const res = await api("/campaigns/draft", {
        method: "POST",
        body: JSON.stringify({ cutoff_date: cutoff }),
      });

      if (res.status === "interrupted") {
        state.activeThreadId = res.thread_id;
        state.threadPendingOffers = res.pending_offers || [];
        state.draftDecisions = {};
        alert.textContent = `Paused for human review (${state.threadPendingOffers.length} draft(s)). Choose Approve or Reject below.`;
        alert.className = "alert-banner success";
        alert.dataset.keep = "1";
        showToast("Drafts created — review and approve below.");
      } else {
        state.activeThreadId = null;
        state.threadPendingOffers = [];
        alert.textContent = res.summary || "Campaign run completed with no pending drafts.";
        alert.className = "alert-banner success";
        alert.dataset.keep = "1";
      }
      await loadAllData();
    } catch (err) {
      alert.textContent = err.message;
      alert.className = "alert-banner";
      alert.dataset.keep = "1";
      showToast("Drafting failed — check banner for details.", true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Draft AI Offers";
    }
  }

  function renderHeaderImageStatus() {
    const info = state.headerImageStatus;
    if (!info) return;
    const tag = $("headerImageStatusTag");
    const preview = $("headerMediaPreview");
    const hint = $("headerImageHint");
    const removeBtn = $("removeHeaderImageBtn");

    if (info.header_image_url) {
      $("campaignHeaderImageUrl").value = info.header_image_url;
    } else if (!document.activeElement || document.activeElement.id !== "campaignHeaderImageUrl") {
      $("campaignHeaderImageUrl").value = "";
    }

    if (info.preview_url) {
      preview.innerHTML = `<img src="${escapeHtml(info.preview_url)}" alt="Template header preview" />`;
    } else {
      preview.innerHTML = `<span>No Image</span>`;
    }

    removeBtn.classList.toggle("hidden", !info.has_image && !info.filename);

    const labels = {
      media_id: "Uploaded to Meta",
      local_file: "Local file (uploads on send)",
      url: "URL saved",
      env_id: "Set via .env Media ID",
      env_url: "Set via .env URL",
      none: "Missing image",
    };
    tag.textContent = labels[info.source] || "No image";
    tag.className = `pill-tag ${info.has_image ? "dark" : ""}`;

    if (info.source === "media_id") {
      hint.textContent = `Ready (Meta media ID: ${info.header_media_id}). Re-uploads automatically before expiry.`;
    } else if (info.source === "local_file") {
      hint.textContent = `Saved locally (${info.filename}). Will upload to Meta automatically on next send.`;
    } else if (info.source === "url") {
      hint.textContent = "Using saved public image URL for all manual and scheduled sends.";
    } else if (info.source === "env_id" || info.source === "env_url") {
      hint.textContent = "Configured in .env.";
    } else {
      hint.textContent = "Your template has an IMAGE header — upload a JPG/PNG (max 5 MB) so Meta accepts sends.";
    }
  }

  function showDeliveryFeedback(delivery, fallbackMsg = "Batch send completed.") {
    const alert = $("campaignAlert");
    const d = delivery || {};
    const errors = (d.details || [])
      .filter((item) => !item.sent && item.error)
      .map((item) => `Offer #${item.message_id || item.client_id} (${item.phone}): ${item.error}`);

    if (d.failed_count && errors.length) {
      alert.textContent = `${d.sent_count || 0} sent, ${d.failed_count} failed — ${errors.join(" | ")}`;
      alert.className = "alert-banner";
      alert.dataset.keep = "1";
      showToast(`Batch send: ${d.sent_count || 0} sent, ${d.failed_count} failed.`, true);
    } else if (d.attempted) {
      alert.textContent = `Successfully sent ${d.sent_count} WhatsApp message(s)!`;
      alert.className = "alert-banner success";
      alert.dataset.keep = "1";
      showToast(`Sent ${d.sent_count} message(s)!`);
    } else {
      alert.dataset.keep = "";
      showToast(fallbackMsg);
    }
  }

  async function handleHeaderFileSelected(e) {
    const file = e.target.files?.[0];
    if (!file) return;
    if (!["image/jpeg", "image/png"].includes(file.type)) {
      showToast("Please select a JPG or PNG image.", true);
      e.target.value = "";
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      showToast("Image must be 5 MB or smaller.", true);
      e.target.value = "";
      return;
    }

    const btn = $("uploadHeaderImageBtn");
    btn.disabled = true;
    btn.textContent = "Uploading...";
    try {
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(new Error("Could not read image file."));
        reader.readAsDataURL(file);
      });
      state.headerImageStatus = await api("/campaigns/header-image/upload", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, data_url: dataUrl }),
      });
      renderHeaderImageStatus();
      showToast("Header image uploaded to Meta!");
    } catch (err) {
      showToast(err.message, true);
      await loadAllData();
    } finally {
      btn.disabled = false;
      btn.textContent = "Upload JPG/PNG to Meta";
      e.target.value = "";
    }
  }

  async function handleSaveHeaderImageUrl() {
    const url = ($("campaignHeaderImageUrl").value || "").trim() || null;
    const btn = $("saveHeaderImageUrlBtn");
    btn.disabled = true;
    try {
      state.headerImageStatus = await api("/campaigns/header-image/url", {
        method: "PUT",
        body: JSON.stringify({ header_image_url: url }),
      });
      renderHeaderImageStatus();
      showToast(url ? "Default header image URL saved." : "Header image URL cleared.");
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  async function handleRemoveHeaderImage() {
    const btn = $("removeHeaderImageBtn");
    btn.disabled = true;
    try {
      state.headerImageStatus = await api("/campaigns/header-image", { method: "DELETE" });
      renderHeaderImageStatus();
      showToast("Header image removed.");
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  async function handleSubmitApprovals() {
    const entries = Object.entries(state.draftDecisions).map(([id, status]) => ({
      message_id: Number(id),
      status,
    }));
    if (!entries.length) {
      showToast("Select Approve or Reject for at least one offer.", true);
      return;
    }

    const btn = $("submitApprovalsBtn");
    btn.disabled = true;
    try {
      if (state.activeThreadId) {
        const res = await api(`/campaigns/${encodeURIComponent(state.activeThreadId)}/approve`, {
          method: "POST",
          body: JSON.stringify({ decisions: entries }),
        });
        state.activeThreadId = null;
        state.threadPendingOffers = [];
        state.draftDecisions = {};
        showDeliveryFeedback(res.delivery, res.summary || "Approvals applied!");
      } else {
        await Promise.all(
          entries.map((d) =>
            api(`/offers/${d.message_id}/status`, {
              method: "PATCH",
              body: JSON.stringify({ status: d.status }),
            })
          )
        );
        const approvedIds = entries.filter((d) => d.status === "approved");
        if (approvedIds.length) {
          const d = await api("/offers/send-approved", { method: "POST" });
          showDeliveryFeedback(d);
        } else {
          $("campaignAlert").dataset.keep = "";
          showToast(`Updated ${entries.length} offer decision(s).`);
        }
        state.draftDecisions = {};
      }
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  // -------------------------------------------------------------------------
  // Customer Support Chat Simulator
  // -------------------------------------------------------------------------

  function renderSupportCustomerOptions() {
    const select = $("supportPhoneSelect");
    const prev = select.value;
    select.innerHTML = state.clients
      .map(
        (c) =>
          `<option value="${escapeHtml(c.phone)}">${escapeHtml(c.name)} (${escapeHtml(c.phone)})</option>`
      )
      .join("");
    if (prev && state.clients.some((c) => c.phone === prev)) {
      select.value = prev;
    }
    renderChatMessages();
  }

  function renderChatMessages() {
    const phone = $("supportPhoneSelect").value;
    const history = state.chatHistory[phone] || [];
    const box = $("chatMessages");
    if (!history.length) {
      box.innerHTML = `<div class="chat-empty">Testing as <strong>${escapeHtml(phone || "—")}</strong>. Send a message below.</div>`;
      return;
    }
    box.innerHTML = history
      .map((m) => `<div class="chat-bubble ${m.role}">${escapeHtml(m.text)}</div>`)
      .join("");
    box.scrollTop = box.scrollHeight;
  }

  async function sendSupportMessage(text) {
    const phone = $("supportPhoneSelect").value;
    if (!phone || !text.trim()) return;
    if (!state.chatHistory[phone]) state.chatHistory[phone] = [];

    state.chatHistory[phone].push({ role: "user", text: text.trim() });
    renderChatMessages();
    $("supportInput").value = "";
    const btn = $("supportSendBtn");
    btn.disabled = true;

    try {
      const res = await api("/support/chat", {
        method: "POST",
        body: JSON.stringify({ verified_phone: phone, message: text.trim() }),
      });
      state.chatHistory[phone].push({ role: "assistant", text: res.reply });
      renderChatMessages();
      await loadAllData();
    } catch (err) {
      state.chatHistory[phone].push({ role: "error", text: err.message });
      renderChatMessages();
    } finally {
      btn.disabled = false;
    }
  }

  // -------------------------------------------------------------------------
  // Knowledge Base (RAG: ChromaDB + Gemini Embeddings)
  // -------------------------------------------------------------------------

  function formatFileSize(bytes) {
    const n = Number(bytes || 0);
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function renderKnowledgeBase() {
    const info = state.knowledgeInfo;
    if (!info) return;

    $("kbStatsTag").textContent = `${info.total_chunks || 0} chunk${info.total_chunks === 1 ? "" : "s"}`;
    $("kbMetaInfo").textContent = `Vector DB: ${info.vector_store} · Embeddings: ${info.embedding_model}`;

    const tbody = $("kbDocsTableBody");
    const docs = info.documents || [];
    if (!docs.length) {
      tbody.innerHTML = `<tr><td colspan="6"><div class="empty-state">No salon PDF or Markdown files uploaded yet.</div></td></tr>`;
      return;
    }

    tbody.innerHTML = docs
      .map(
        (d) => `
        <tr>
          <td><strong>${escapeHtml(d.filename)}</strong></td>
          <td><span class="status-badge dark" style="text-transform:uppercase">${escapeHtml(d.file_type)}</span></td>
          <td>${formatFileSize(d.file_size)}</td>
          <td><strong>${d.chunk_count || 0}</strong></td>
          <td>${formatDateTimeShort(d.uploaded_at)}</td>
          <td><button type="button" class="btn-danger-sm" data-kb-delete="${d.id}">Delete</button></td>
        </tr>`
      )
      .join("");

    tbody.querySelectorAll("[data-kb-delete]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api(`/knowledge/documents/${btn.dataset.kbDelete}`, { method: "DELETE" });
          showToast("Document deleted from ChromaDB.");
          await loadAllData();
        } catch (err) {
          showToast(err.message, true);
        } finally {
          btn.disabled = false;
        }
      });
    });
  }

  async function handleKnowledgeFileSelected(e) {
    const file = e.target.files?.[0];
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (!lower.endsWith(".pdf") && !lower.endsWith(".md") && !lower.endsWith(".markdown")) {
      showToast("Only .pdf and .md files are supported.", true);
      e.target.value = "";
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      showToast("File must be 10 MB or smaller.", true);
      e.target.value = "";
      return;
    }

    const btn = $("kbUploadBtn");
    const alert = $("kbAlert");
    btn.disabled = true;
    btn.textContent = "Embedding & Indexing...";
    alert.classList.add("hidden");

    try {
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(new Error("Could not read file."));
        reader.readAsDataURL(file);
      });
      const created = await api("/knowledge/upload", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, data_url: dataUrl }),
      });
      alert.textContent = `Indexed "${created.filename}" (${created.chunk_count} chunk(s)) in ChromaDB!`;
      alert.className = "alert-banner success";
      showToast(`Indexed ${created.filename}!`);
      await loadAllData();
    } catch (err) {
      alert.textContent = err.message;
      alert.className = "alert-banner";
      showToast("Upload failed — check banner for details.", true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Upload PDF or MD File";
      e.target.value = "";
    }
  }

  async function handleKnowledgeSearch(e) {
    e.preventDefault();
    const query = $("kbSearchInput").value.trim();
    if (!query) return;
    const btn = $("kbSearchBtn");
    const box = $("kbSearchResults");
    btn.disabled = true;
    btn.textContent = "Searching...";
    try {
      const res = await api("/knowledge/search", {
        method: "POST",
        body: JSON.stringify({ query, top_k: 4 }),
      });
      const matches = res.matches || [];
      if (!matches.length) {
        box.innerHTML = `<div class="empty-state">No matching chunks found in ChromaDB.</div>`;
        return;
      }
      box.innerHTML = matches
        .map(
          (m) => `
          <div class="offer-card">
            <div class="offer-card-head">
              <strong>${escapeHtml(m.source)}</strong>
              <span class="status-badge green">${Math.round((m.score || 0) * 100)}% match</span>
            </div>
            <p style="white-space:pre-wrap;font-size:0.8rem;">${escapeHtml(m.text)}</p>
          </div>`
        )
        .join("");
    } catch (err) {
      box.innerHTML = `<div class="alert-banner" style="margin-top:0;">${escapeHtml(err.message)}</div>`;
    } finally {
      btn.disabled = false;
      btn.textContent = "Search";
    }
  }

  // -------------------------------------------------------------------------
  // Shareable Demo QR Code
  // -------------------------------------------------------------------------

  async function initDemoQrPanel() {
    let savedPhone = localStorage.getItem("udang_demo_qr_phone") || "";
    try {
      const cfg = await api("/demo/config");
      $("demoActiveCountTag").textContent = `${cfg.active_sessions || 0} live`;
      if (!savedPhone && cfg.business_number) {
        savedPhone = cfg.business_number;
      }
    } catch (_) {
      // ignore if offline
    }
    if (savedPhone) {
      $("demoQrPhoneInput").value = savedPhone;
      renderDemoQr(savedPhone);
    }
  }

  function renderDemoQr(rawPhone) {
    const digits = String(rawPhone || "").replace(/\D/g, "");
    if (digits.length < 10) {
      $("demoQrBox").classList.add("hidden");
      return;
    }
    const waDigits = digits.length === 10 ? `91${digits}` : digits;
    const waUrl = `https://wa.me/${waDigits}?text=DEMO`;
    localStorage.setItem("udang_demo_qr_phone", waDigits);

    $("demoQrImg").src = `/demo/qr?phone=${encodeURIComponent(waDigits)}&keyword=DEMO`;
    $("demoWaLink").href = waUrl;
    $("demoWaLink").textContent = waUrl;
    $("demoDownloadPngBtn").href = `/demo/qr/png?phone=${encodeURIComponent(waDigits)}&keyword=DEMO`;
    $("demoQrBox").classList.remove("hidden");
  }

  // -------------------------------------------------------------------------
  // Health Check
  // -------------------------------------------------------------------------

  async function checkHealth() {
    const el = $("healthStatus");
    el.textContent = "Checking...";
    try {
      const res = await api("/health");
      el.textContent = res.status === "ok" ? "Online" : res.status;
      el.style.color = "#07592a";
    } catch (_) {
      el.textContent = "Offline";
      el.style.color = "#a91616";
    }
  }

  // -------------------------------------------------------------------------
  // Event Binding & Boot
  // -------------------------------------------------------------------------

  function init() {
    $("dateSubtitle").textContent = formatTodayHeader();

    document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });

    $("schedViewSettingsBtn").addEventListener("click", () => switchView("settings"));
    $("alertsBtn").addEventListener("click", () => switchView("campaigns"));

    $("mobileMenuBtn").addEventListener("click", () => {
      $("sidebar").classList.add("open");
      $("sidebarBackdrop").classList.add("open");
    });
    $("sidebarBackdrop").addEventListener("click", closeMobileSidebar);

    // Quick search
    const openSearch = () => {
      $("quickSearchBar").classList.remove("hidden");
      $("quickSearchInput").focus();
    };
    const closeSearch = () => {
      $("quickSearchBar").classList.add("hidden");
    };
    $("quickSearchBtn").addEventListener("click", openSearch);
    $("quickSearchClose").addEventListener("click", closeSearch);
    $("quickSearchInput").addEventListener("input", (e) => {
      $("clientsFilterInput").value = e.target.value;
      renderClients();
      if (state.activeView !== "clients" && e.target.value.trim()) {
        switchView("clients");
      }
    });

    // Chart mode toggle
    $("habitsModeSelect").addEventListener("change", renderHabitsChart);

    // Check-In
    renderServiceChips();
    $("ciLookupBtn").addEventListener("click", lookupClientForCheckin);
    $("ciPhone").addEventListener("blur", lookupClientForCheckin);
    ["ciName", "ciPhone", "ciAmount"].forEach((id) => {
      $(id).addEventListener("input", updateCheckinSummary);
    });
    document.querySelectorAll('input[name="ciPayment"]').forEach((r) => {
      r.addEventListener("change", updateCheckinSummary);
    });
    $("ciAddServiceBtn").addEventListener("click", () => {
      const val = $("ciCustomService").value.trim();
      if (!val) return;
      state.selectedServices.add(val);
      $("ciCustomService").value = "";
      renderServiceChips();
      updateCheckinSummary();
    });
    $("checkinForm").addEventListener("submit", handleCheckinSubmit);
    $("ciResetBtn").addEventListener("click", resetCheckinForm);

    // Clients filter & modal
    $("clientsFilterInput").addEventListener("input", renderClients);
    $("modalCloseBtn").addEventListener("click", () =>
      $("clientModalBackdrop").classList.add("hidden")
    );
    $("clientModalBackdrop").addEventListener("click", (e) => {
      if (e.target === $("clientModalBackdrop")) {
        $("clientModalBackdrop").classList.add("hidden");
      }
    });

    // Delete confirmation modal
    $("deleteModalCloseBtn").addEventListener("click", closeDeleteModal);
    $("deleteCancelBtn").addEventListener("click", closeDeleteModal);
    $("deleteModalBackdrop").addEventListener("click", (e) => {
      if (e.target === $("deleteModalBackdrop")) closeDeleteModal();
    });
    $("deleteConfirmBtn").addEventListener("click", async () => {
      if (!pendingDeleteClient) return;
      const { clientId, name } = pendingDeleteClient;
      const btn = $("deleteConfirmBtn");
      btn.disabled = true;
      try {
        await api(`/clients/${clientId}`, { method: "DELETE" });
        closeDeleteModal();
        showToast(`Deleted ${name}.`);
        await loadAllData();
      } catch (err) {
        showToast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });

    // Transactions filter
    $("txPaymentFilter").addEventListener("change", renderTransactions);

    // Promo Offers
    $("poPickBannerBtn").addEventListener("click", () => $("poBannerFileInput").click());
    $("poBannerFileInput").addEventListener("change", handleOfferBannerSelected);
    $("poClearBannerBtn").addEventListener("click", clearPendingOfferBanner);
    $("promoOfferForm").addEventListener("submit", handleCreatePromoOffer);
    $("poResetBtn").addEventListener("click", () => {
      $("promoOfferForm").reset();
      $("poInterval").value = 1440;
      $("poCooldown").value = 14;
      $("poInactiveDays").value = 0;
      $("poUseAi").checked = true;
      $("poEnabled").checked = true;
      clearPendingOfferBanner();
    });

    // Campaigns & Auto-Scheduler
    $("uploadHeaderImageBtn").addEventListener("click", () =>
      $("campaignHeaderFileInput").click()
    );
    $("campaignHeaderFileInput").addEventListener("change", handleHeaderFileSelected);
    $("saveHeaderImageUrlBtn").addEventListener("click", handleSaveHeaderImageUrl);
    $("removeHeaderImageBtn").addEventListener("click", handleRemoveHeaderImage);
    $("schedulerForm").addEventListener("submit", handleSaveScheduler);
    $("schedRunNowBtn").addEventListener("click", () => handleRunSchedulerNow($("schedRunNowBtn")));
    $("dashConfigureSchedBtn").addEventListener("click", () => switchView("settings"));
    $("thankYouSettingsForm").addEventListener("submit", handleSaveThankYouSettings);
    $("tyRunNowBtn").addEventListener("click", handleRunThankYouNow);
    $("settingsOfferForm").addEventListener("submit", handleSaveSettingsOffer);
    $("setOfferRunNowBtn").addEventListener("click", () => handleRunSchedulerNow($("setOfferRunNowBtn")));
    $("draftCampaignForm").addEventListener("submit", handleDraftCampaign);
    $("submitApprovalsBtn").addEventListener("click", handleSubmitApprovals);
    $("sendApprovedBatchBtn").addEventListener("click", async () => {
      const btn = $("sendApprovedBatchBtn");
      btn.disabled = true;
      try {
        const d = await api("/offers/send-approved", { method: "POST" });
        showDeliveryFeedback(d);
        await loadAllData();
      } catch (err) {
        showToast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });

    // Knowledge Base (RAG)
    $("kbUploadBtn").addEventListener("click", () => $("kbFileInput").click());
    $("kbFileInput").addEventListener("change", handleKnowledgeFileSelected);
    $("kbSearchForm").addEventListener("submit", handleKnowledgeSearch);

    // Support chat & Demo QR
    $("demoQrGenBtn").addEventListener("click", () => {
      const val = $("demoQrPhoneInput").value.trim();
      if (!val.replace(/\D/g, "")) {
        showToast("Enter your WhatsApp business phone number.", true);
        return;
      }
      renderDemoQr(val);
    });
    $("demoCopyLinkBtn").addEventListener("click", async () => {
      const link = $("demoWaLink").textContent;
      if (!link) return;
      try {
        await navigator.clipboard.writeText(link);
        showToast("Demo link copied!");
      } catch (_) {
        showToast(link);
      }
    });
    $("supportPhoneSelect").addEventListener("change", renderChatMessages);
    $("supportChatForm").addEventListener("submit", (e) => {
      e.preventDefault();
      sendSupportMessage($("supportInput").value);
    });
    document.querySelectorAll("[data-prompt]").forEach((btn) => {
      btn.addEventListener("click", () => sendSupportMessage(btn.dataset.prompt));
    });

    // Auth & Settings
    $("authForm").addEventListener("submit", handleAuthSubmit);
    $("logoutBtn").addEventListener("click", handleLogout);
    $("changePasswordForm").addEventListener("submit", handleChangePassword);
    $("recheckHealthBtn").addEventListener("click", checkHealth);

    bootAuth();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
