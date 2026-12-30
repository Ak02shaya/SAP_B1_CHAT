(function () {
  let activeWorkspace = null;
  let activeDashboardId = null;
  let refreshController = null;
  let dashboardCreationInProgress = false;
  let dashboardListRequestToken = 0;

  function elements() {
    return {
      screen: document.getElementById("dashboard-screen"),
      workspacesScreen: document.getElementById("workspaces-screen"),
      chatContainer: document.getElementById("chat-messages-container"),
      chatInput: document.querySelector(".chat-input-wrapper"),
      breadcrumb: document.getElementById("dashboard-breadcrumb"),
      title: document.getElementById("dashboard-title"),
      description: document.getElementById("dashboard-description"),
      create: document.getElementById("dashboard-create-btn"),
      back: document.getElementById("dashboard-back-btn"),
      refresh: document.getElementById("dashboard-refresh-btn"),
      loading: document.getElementById("dashboard-loading"),
      error: document.getElementById("dashboard-error"),
      list: document.getElementById("dashboard-list"),
      detail: document.getElementById("dashboard-detail")
    };
  }

  function renderDashboardCards(dashboards) {
    const el = elements();
    el.list.innerHTML = "";
    if (dashboards.length === 0) {
      el.list.innerHTML = '<div class="dashboard-empty">No dashboards in this workspace yet. Click "+ Create Dashboard" above to generate one.</div>';
      return;
    }

    dashboards.forEach(dashboard => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "dashboard-card";
      card.innerHTML = `
        <span class="dashboard-card-icon">📊</span>
        <span class="dashboard-card-name"></span>
        <span class="dashboard-card-status"></span>`;
      card.querySelector(".dashboard-card-name").textContent =
        dashboard.dhbName || `Dashboard ${dashboard.dhbId}`;
      card.querySelector(".dashboard-card-status").textContent =
        dashboard.dhbStatus || "COMPLETED";
      card.addEventListener("click", () => openDashboard(dashboard.dhbId, false));
      el.list.appendChild(card);
    });
  }

  function showError(el, message) {
    el.textContent = message.replace(/^\{.*?"detail":\s*"?/, "").replace(/"?\}$/, "");
    el.classList.remove("hidden");
  }

  async function loadList() {
    if (!activeWorkspace) return;
    const workspace = activeWorkspace;
    const requestToken = ++dashboardListRequestToken;
    const el = elements();
    el.loading.classList.remove("hidden");
    el.error.classList.add("hidden");
    el.list.innerHTML = "";
    el.detail.classList.add("hidden");
    el.detail.innerHTML = "";
    el.back.classList.add("hidden");
    if (el.refresh) el.refresh.classList.add("hidden");
    el.create.classList.remove("hidden");
    el.title.textContent = "Dashboards";
    if (el.description) el.description.textContent = "";

    try {
      const data = await window.DashboardApi.list(
        workspace.userId,
        workspace.wsId
      );
      if (requestToken !== dashboardListRequestToken) return;
      if (!data || !Array.isArray(data.dashboards)) {
        throw new Error("Unexpected dashboard response");
      }
      if (window.syncWorkspaceDashboards) {
        window.syncWorkspaceDashboards(workspace.wsId, data.dashboards);
      }
      renderDashboardCards(data.dashboards);
    } catch (error) {
      if (requestToken !== dashboardListRequestToken) return;
      showError(el.error, error.message || "Could not load dashboards.");
    } finally {
      if (requestToken === dashboardListRequestToken) {
        el.loading.classList.add("hidden");
      }
    }
  }

  async function openDashboard(dashboardId, forceRefresh = false) {
    if (!activeWorkspace) return;
    activeDashboardId = dashboardId;
    window.activeDashboardId = dashboardId;
    closeCreateDashboardPanel();
    if (refreshController) refreshController.abort();
    refreshController = new AbortController();
    const el = elements();
    el.loading.classList.remove("hidden");
    el.error.classList.add("hidden");
    el.list.classList.add("hidden");
    el.detail.classList.remove("hidden");
    el.detail.innerHTML = `<div class="dashboard-grid">${'<div class="dashboard-skeleton"></div>'.repeat(6)}</div>`;
    el.back.classList.remove("hidden");
    el.create.classList.add("hidden");
    el.title.textContent = "Loading dashboard...";
    let refreshInterval = null;

    try {
      const saved = await window.DashboardApi.saved(
        activeWorkspace.userId,
        activeWorkspace.wsId,
        dashboardId
      );
      el.title.textContent = saved.dhbName || `Dashboard ${saved.dhbId}`;
      if (el.description) el.description.textContent = saved.dhbPrompt || "";
      if (window.updateAppBreadcrumb) window.updateAppBreadcrumb(saved.dhbName || `Dashboard ${saved.dhbId}`);

      const hasSavedDashboard = Boolean(saved.dashboard || saved.dashboardJson);
      const progress = document.getElementById("dashboard-progress");
      const progressBar = document.getElementById("dashboard-progress-bar");
      const refreshStatus = document.getElementById("dashboard-refresh-status");
      const refreshButton = document.getElementById("dashboard-refresh-btn");
      if (refreshButton) refreshButton.classList.remove("hidden");

      if (hasSavedDashboard) {
        window.DashboardRenderer.render(
          el.detail,
          saved.dashboard || saved.dashboardJson,
          saved.queryResults || {}
        );
      }

      if (!forceRefresh && hasSavedDashboard) {
        if (progress) progress.classList.add("hidden");
        return;
      }

      el.detail.querySelectorAll(".dashboard-component").forEach(card => card.classList.add("dashboard-widget-updating"));
      if (progress) progress.classList.remove("hidden");
      if (refreshStatus) refreshStatus.textContent = "Updating live HANA data...";
      if (progressBar) progressBar.style.width = "12%";
      const savedQueryCount = Array.isArray(saved.queries) ? saved.queries.length : 1;
      let completedQueries = 0;
      refreshInterval = setInterval(() => {
        completedQueries = Math.min(savedQueryCount, completedQueries + 1);
        if (refreshStatus) refreshStatus.textContent =
          `Refreshing queries ${completedQueries} of ${savedQueryCount}...`;
        if (progressBar) progressBar.style.width =
          `${12 + Math.round((completedQueries / savedQueryCount) * 78)}%`;
      }, 350);

      const dashboard = await window.DashboardApi.refresh(
        activeWorkspace.userId,
        activeWorkspace.wsId,
        dashboardId,
        refreshController.signal
      );
      clearInterval(refreshInterval);
      el.title.textContent = dashboard.dhbName || saved.dhbName || `Dashboard ${dashboard.dhbId}`;
      if (window.updateAppBreadcrumb) window.updateAppBreadcrumb(dashboard.dhbName || saved.dhbName || `Dashboard ${dashboard.dhbId}`);
      window.DashboardRenderer.render(
        el.detail,
        dashboard.dashboard || dashboard.dashboardJson,
        dashboard.queryResults || {}
      );
      el.detail.querySelectorAll(".dashboard-component").forEach((card, index) => {
        card.classList.remove("dashboard-widget-updating");
        card.classList.add("dashboard-widget-fade");
        card.style.animationDelay = `${index * 70}ms`;
      });
      if (progressBar) progressBar.style.width = "100%";
      if (refreshStatus) {
        refreshStatus.textContent = "Updated just now";
        setTimeout(() => {
          if (progress) progress.classList.add("hidden");
        }, 700);
      }
    } catch (error) {
      if (refreshInterval) clearInterval(refreshInterval);
      if (error.name !== "AbortError") {
        el.detail.querySelectorAll(".dashboard-component").forEach(card => {
          card.classList.remove("dashboard-widget-updating");
          card.classList.add("dashboard-widget-error");
          if (!card.querySelector(".dashboard-widget-error-note")) {
            const note = document.createElement("div");
            note.className = "dashboard-widget-error-note";
            note.textContent = "Showing data from saved JSON";
            card.appendChild(note);
            const retry = document.createElement("button");
            retry.type = "button";
            retry.textContent = "Retry";
            retry.addEventListener("click", () => openDashboard(activeDashboardId, true));
            card.appendChild(retry);
          }
        });
        showError(el.error, error.message || "Could not refresh dashboard.");
      }
    } finally {
      el.loading.classList.add("hidden");
    }
  }

  function openCreateDashboardPanel() {
    if (!activeWorkspace || dashboardCreationInProgress) return;
    const panel = document.getElementById("dashboard-create-panel");
    const nameInput = document.getElementById("dhb-modal-name");
    const promptInput = document.getElementById("dhb-modal-prompt");
    const errEl = document.getElementById("dhb-modal-error");
    if (!panel || !nameInput || !promptInput) return;
    nameInput.value = "";
    promptInput.value = "";
    if (errEl) errEl.classList.add("hidden");
    panel.classList.remove("hidden");
    promptInput.focus();
  }

  function closeCreateDashboardPanel() {
    const panel = document.getElementById("dashboard-create-panel");
    if (panel) panel.classList.add("hidden");
  }

  async function submitCreateDashboard(name, requirement) {
    if (!activeWorkspace || dashboardCreationInProgress) return;
    dashboardCreationInProgress = true;
    closeCreateDashboardPanel();

    const el = elements();
    el.loading.classList.remove("hidden");
    el.error.classList.add("hidden");
    el.create.disabled = true;
    el.list.classList.add("hidden");
    el.detail.classList.remove("hidden");
    el.detail.innerHTML = `<div class="dashboard-grid">${'<div class="dashboard-skeleton"></div>'.repeat(6)}</div>`;
    el.back.classList.remove("hidden");
    el.create.classList.add("hidden");
    el.title.textContent = "Generating AI dashboard...";

    try {
      const dashboard = await window.DashboardApi.create(
        activeWorkspace.userId,
        activeWorkspace.wsId,
        name.trim(),
        requirement.trim()
      );
      el.title.textContent = dashboard.dhbName || name.trim();
      if (el.description) el.description.textContent = requirement.trim();
      if (el.refresh) el.refresh.classList.remove("hidden");
      if (window.upsertWorkspaceDashboard) {
        window.upsertWorkspaceDashboard(activeWorkspace.wsId, dashboard);
      }
      if (window.refreshWorkspaceDashboards) {
        window.refreshWorkspaceDashboards(activeWorkspace.wsId);
      }
      try {
        const latest = await window.DashboardApi.list(
          activeWorkspace.userId,
          activeWorkspace.wsId
        );
        if (!latest || !Array.isArray(latest.dashboards)) {
          throw new Error("Unexpected dashboard response");
        }
        renderDashboardCards(latest.dashboards);
      } catch (error) {
        showError(el.error, `Dashboard was created, but its list could not be refreshed: ${error.message}`);
      }
      window.DashboardRenderer.render(
        el.detail,
        dashboard.dashboard,
        dashboard.queryResults || {}
      );
    } catch (error) {
      el.detail.innerHTML = "";
      showError(el.error, error.message || "Could not create dashboard.");
    } finally {
      el.loading.classList.add("hidden");
      el.create.disabled = false;
      dashboardCreationInProgress = false;
    }
  }

  window.DashboardManager = {
    open(userId, wsId, wsName) {
      activeWorkspace = { userId, wsId, wsName };
      const el = elements();
      if (el.workspacesScreen) el.workspacesScreen.classList.add("hidden");
      el.screen.classList.remove("hidden");
      el.chatContainer.classList.add("hidden");
      el.chatInput.classList.add("hidden");
      if (el.breadcrumb) el.breadcrumb.textContent = wsName || `Project ${wsId}`;
      el.list.classList.remove("hidden");
      loadList();
    },

    requestCreate() {
      openCreateDashboardPanel();
    },

    openDashboard(dashboardId) {
      openDashboard(dashboardId, false);
    },

    close() {
      closeCreateDashboardPanel();
      if (refreshController) {
        refreshController.abort();
        refreshController = null;
      }
      const el = elements();
      el.screen.classList.add("hidden");
      el.chatContainer.classList.remove("hidden");
      el.chatInput.classList.remove("hidden");
      activeDashboardId = null;
      window.activeDashboardId = null;
      if (window.updateAppBreadcrumb) window.updateAppBreadcrumb();
      window.DashboardCharts.disposeAll();
    }
  };

  document.addEventListener("DOMContentLoaded", () => {
    const create = document.getElementById("dashboard-create-btn");
    const back = document.getElementById("dashboard-back-btn");
    const refresh = document.getElementById("dashboard-refresh-btn");
    const modalForm = document.getElementById("dashboard-modal-form");
    const modalClose = document.getElementById("dhb-panel-close");
    const modalCancel = document.getElementById("dhb-modal-cancel");

    if (create) create.addEventListener("click", openCreateDashboardPanel);
    if (modalClose) modalClose.addEventListener("click", closeCreateDashboardPanel);
    if (modalCancel) modalCancel.addEventListener("click", closeCreateDashboardPanel);

    if (modalForm) {
      document.querySelectorAll("#dhb-preset-chips .modal-preset-chip").forEach(chip => {
        chip.addEventListener("click", () => {
          const nameInput = document.getElementById("dhb-modal-name");
          const promptInput = document.getElementById("dhb-modal-prompt");
          if (nameInput) nameInput.value = chip.getAttribute("data-name") || "";
          if (promptInput) promptInput.value = chip.getAttribute("data-prompt") || "";
        });
      });

      modalForm.addEventListener("submit", event => {
        event.preventDefault();
        const rawName = document.getElementById("dhb-modal-name")?.value || "";
        const requirement = (document.getElementById("dhb-modal-prompt")?.value || "").trim();
        const errEl = document.getElementById("dhb-modal-error");
        if (!requirement) {
          if (errEl) {
            errEl.textContent = "Please enter an analytical requirement.";
            errEl.classList.remove("hidden");
          }
          return;
        }
        const autoName = rawName.trim() || requirement
          .replace(/[^a-zA-Z0-9\s]/g, " ")
          .trim()
          .split(/\s+/)
          .slice(0, 4)
          .map(w => w.charAt(0).toUpperCase() + w.slice(1))
          .join(" ") || "AI Analytics Dashboard";
        submitCreateDashboard(autoName, requirement);
      });
    }

    if (refresh) refresh.addEventListener("click", () => {
      if (activeDashboardId) openDashboard(activeDashboardId, true);
    });
    if (back) back.addEventListener("click", () => {
      closeCreateDashboardPanel();
      if (refreshController) {
        refreshController.abort();
        refreshController = null;
      }
      const el = elements();
      if (el.refresh) el.refresh.classList.add("hidden");
      const progress = document.getElementById("dashboard-progress");
      if (progress) progress.classList.add("hidden");
      window.DashboardCharts.disposeAll();
      el.list.classList.remove("hidden");
      loadList();
    });
  });
})();