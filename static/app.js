/**
 * SAP Business One Copilot - Frontend Application Logic
 * Features: Continuous Non-Stop Voice-to-Text, Rotating "Thinking..." State, Zero Clutter
 */

document.addEventListener("DOMContentLoaded", () => {
  // --- 1. DOM Elements ---
  const loginScreen = document.getElementById("login-screen");
  const appScreen = document.getElementById("app-screen");
  const appLayout = appScreen;
  const loginForm = document.getElementById("login-form");
  const loginError = document.getElementById("login-error");
  const usernameInput = document.getElementById("username");
  const passwordInput = document.getElementById("password");
  const togglePasswordBtn = document.getElementById("toggle-password");
  
  const sidebarUserName = document.getElementById("sidebar-user-name");
  const userAvatarInitial = document.getElementById("user-avatar-initial");
  const messagesContainer = document.getElementById("chat-messages-container");
  const messagesList = document.getElementById("messages-list");
  const emptyState = document.getElementById("empty-state");
  const chatForm = document.getElementById("chat-form");
  const promptInput = document.getElementById("prompt-input");
  const sendBtn = document.getElementById("send-btn");
  const micBtn = document.getElementById("mic-btn");
  const starterCards = document.querySelectorAll(".starter-card");
  const newChatBtn = document.getElementById("new-chat-btn");
  const clearSessionBtn = document.getElementById("clear-session-btn");
  const logoutBtn = document.getElementById("logout-btn");
  const workspacesBtn = document.getElementById("workspaces-btn");
  const workspaceNavigation = document.getElementById("workspace-navigation");
  const workspacePanel = document.getElementById("workspace-panel");
  const workspaceProjectsTree = document.getElementById("workspace-projects-tree");
  const sidebarToggleBtn = document.getElementById("sidebar-toggle-btn");
  const appBreadcrumb = document.getElementById("app-breadcrumb");

  let currentUsername = sessionStorage.getItem("sap_user") || null;
  let currentUserId = Number(sessionStorage.getItem("sap_u_id")) || null;
  let currentChatId = Number(sessionStorage.getItem("sap_chat_id")) || null;
  let currentQuesId = Number(sessionStorage.getItem("sap_ques_id")) || 1;
  let currentChatTitle = sessionStorage.getItem("sap_chat_title") || null;
  let activeCharts = [];
  let currentSessionId = "sess_" + Date.now();

  // [WORKSPACE] Track active Project ID & Name (null when using normal Recent Chats)
  let currentWsId = sessionStorage.getItem("sap_ws_id") ? Number(sessionStorage.getItem("sap_ws_id")) : null;
  let currentWsName = sessionStorage.getItem("sap_ws_name") || null;
  // [WORKSPACE] Stores [{ ws_id, ws_name, expanded, chats: [...] }] fetched from HANA
  let workspaceTreeData = [];
  let workspaceTreeRequestToken = 0;
  let workspaceNavigationOpen = sessionStorage.getItem("sap_workspace_nav_open") === "1";
  const dashboardRequestTokens = new Map();
  let workspaceChatCreationBusy = false;

  function updateBreadcrumb(viewTitle = null) {
    if (!appBreadcrumb) return;
    appBreadcrumb.innerHTML = "";

    if (currentWsId) {
      const workspacePart = document.createElement("button");
      workspacePart.type = "button";
      workspacePart.className = "breadcrumb-item breadcrumb-workspace";
      workspacePart.textContent = "Workspaces";
      workspacePart.addEventListener("click", openWorkspaceNavigation);

      const separatorOne = document.createElement("span");
      separatorOne.className = "breadcrumb-separator";
      separatorOne.textContent = ">";

      const workspaceName = document.createElement("span");
      workspaceName.className = "breadcrumb-item";
      workspaceName.textContent = currentWsName || `Workspace ${currentWsId}`;

      appBreadcrumb.append(workspacePart, separatorOne, workspaceName);

      const selectedTitle = viewTitle || currentChatTitle;
      if (selectedTitle) {
        const separatorTwo = document.createElement("span");
        separatorTwo.className = "breadcrumb-separator";
        separatorTwo.textContent = ">";
        const chatName = document.createElement("span");
        chatName.className = "breadcrumb-item breadcrumb-current";
        chatName.textContent = selectedTitle;
        appBreadcrumb.append(separatorTwo, chatName);
      }

    } else if (workspaceNavigationOpen && !viewTitle) {
      const item = document.createElement("span");
      item.className = "breadcrumb-item";
      item.textContent = "Workspaces";
      appBreadcrumb.appendChild(item);
    } else {
      const item = document.createElement("span");
      item.className = "breadcrumb-item";
      item.textContent = viewTitle || "New Conversation";
      appBreadcrumb.appendChild(item);
    }
  }

  window.updateAppBreadcrumb = updateBreadcrumb;

  // --- Dynamic Per-User Conversation Management ---
  const convCountBadge = document.getElementById("conv-count-badge");
  const conversationsList = document.getElementById("conversations-list");

  function getStorageKey() {
    return "sap_conversations_" + (currentUsername || "guest");
  }

  function getUserConversations() {
    try {
      const data = localStorage.getItem(getStorageKey());
      return data ? JSON.parse(data) : [];
    } catch (e) {
      return [];
    }
  }

  function saveUserConversations(convs) {
    try {
      localStorage.setItem(getStorageKey(), JSON.stringify(convs));
    } catch (e) {
      console.warn("Storage quota exceeded or error saving chats", e);
    }
  }

  function formatTime(timestamp) {
    const d = new Date(timestamp);
    const now = new Date();
    const isToday = d.toDateString() === now.toDateString();
    if (isToday) {
      return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    }
    return d.toLocaleDateString([], { month: 'short', day: 'numeric' });
  }

  function renderConversationsList() {
    if (!conversationsList) return;
    const convs = getUserConversations();
    if (convCountBadge) {
      convCountBadge.textContent = convs.length;
    }
    conversationsList.innerHTML = "";

    if (convs.length === 0) {
      const emptyHint = document.createElement("div");
      emptyHint.className = "conv-empty-hint";
      emptyHint.innerHTML = "No saved chats yet.<br>Ask a question to begin.";
      conversationsList.appendChild(emptyHint);
      return;
    }

    convs.forEach(conv => {
      //const item = document.createElement("div");
      // [WORKSPACE] Only highlight a Recent Chat if user is not currently inside a Workspace project
      const isActive = !currentWsId && conv.id === currentSessionId;
      const item = document.createElement("div");
      item.className = `conversation-item ${isActive ? "active" : ""}`;

      //item.className = `conversation-item ${conv.id === currentSessionId ? "active" : ""}`;
      item.setAttribute("data-id", conv.id);

      item.innerHTML = `
        <div class="conv-item-left">
          <span class="conv-item-icon">💬</span>
          <div class="conv-item-text">
            <span class="conv-item-title" title="${escapeHtml(conv.title)}">${escapeHtml(conv.title)}</span>
            <span class="conv-item-time">${escapeHtml(conv.timeStr || '')}</span>
          </div>
        </div>
        <button class="delete-conv-btn" title="Delete conversation" data-id="${conv.id}">🗑️</button>
      `;

      item.addEventListener("click", (e) => {
        if (e.target.closest(".delete-conv-btn")) return;
        selectConversation(conv.id);
      });

      const delBtn = item.querySelector(".delete-conv-btn");
      if (delBtn) {
        delBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          deleteConversation(conv.id);
        });
      }

      conversationsList.appendChild(item);
    });
  }

  function selectConversation(sessionId) {
    stopListening();
    if (window.DashboardManager) window.DashboardManager.close();

    // [WORKSPACE] Exit workspace mode when selecting a normal Recent Chat
    currentWsId = null;
    currentWsName = null;
    sessionStorage.removeItem("sap_ws_id");
    sessionStorage.removeItem("sap_ws_name");
    renderWorkspaceTree();
    updateBreadcrumb();

    currentSessionId = sessionId;
    const convs = getUserConversations();
    const conv = convs.find(c => c.id === sessionId);
    if (!conv) return;

    if (conv.backendChatId) {
      currentChatId = Number(conv.backendChatId);
      currentQuesId = Number(conv.quesId) || 1;
      currentChatTitle = conv.chatTitle || null;
      sessionStorage.setItem("sap_chat_id", String(currentChatId));
      sessionStorage.setItem("sap_ques_id", String(currentQuesId));
      if (currentChatTitle) {
        sessionStorage.setItem("sap_chat_title", currentChatTitle);
      } else {
        sessionStorage.removeItem("sap_chat_title");
      }
    }

    renderConversationsList();
    updateBreadcrumb();

    // Render all saved messages
    messagesList.innerHTML = "";
    emptyState.classList.add("hidden");

    if (conv.messages && conv.messages.length > 0) {
      conv.messages.forEach(msg => {
        try {
          if (msg.role === "user") {
            const row = document.createElement("div");
            row.className = "chat-row user";
            row.innerHTML = `
              <div class="chat-bubble">${escapeHtml(msg.text)}</div>
              <div class="chat-avatar">👤</div>
            `;
            messagesList.appendChild(row);
          } else if (msg.role === "assistant") {
            const row = document.createElement("div");
            row.className = "chat-row assistant";
            const bubble = document.createElement("div");
            bubble.className = "chat-bubble";

            const content = document.createElement("div");
            content.innerHTML = window.marked ? marked.parse(msg.text || "") : escapeHtml(msg.text || "");
            bubble.appendChild(content);

            if (msg.visual) {
              const chartBox = document.createElement("div");
              bubble.appendChild(chartBox);
              try {
                renderVisualChart(chartBox, msg.visual);
              } catch (chartErr) {
                console.warn("Could not render cached chart", chartErr);
              }
            }

            if (msg.pdfContent) appendPdfDownloadButton(bubble, msg.pdfContent);

            if (msg.sql) {
              const excelBox = document.createElement("div");
              const dlBtn = document.createElement("button");
              dlBtn.className = "excel-download-btn";
              dlBtn.innerHTML = `<span>📥 Download Excel Report (.xlsx)</span>`;
              dlBtn.onclick = () => downloadExcel(msg.sql);
              excelBox.appendChild(dlBtn);
              bubble.appendChild(excelBox);
            }

            if (msg.followups && msg.followups.length > 0) {
              const wrap = document.createElement("div");
              wrap.className = "followups-wrapper";
              msg.followups.forEach(f => {
                const b = document.createElement("button");
                b.className = "followup-btn";
                b.textContent = f;
                b.onclick = () => {
                  promptInput.value = f;
                  submitCurrentPrompt();
                };
                wrap.appendChild(b);
              });
              bubble.appendChild(wrap);
            }

            row.innerHTML = `<div class="chat-avatar">🤖</div>`;
            row.appendChild(bubble);
            messagesList.appendChild(row);
          }
        } catch (msgErr) {
          console.warn("Error rendering cached message", msgErr);
        }
      });
    } else {
      emptyState.classList.remove("hidden");
    }

    scrollToBottom();
  }

  function deleteConversation(sessionId) {
    let convs = getUserConversations();
    convs = convs.filter(c => c.id !== sessionId);
    saveUserConversations(convs);

    if (currentSessionId === sessionId) {
      createBackendConversation();
    } else {
      renderConversationsList();
    }
  }
    if (workspacesBtn) workspacesBtn.addEventListener("click", toggleWorkspaceNavigation);

    function setSidebarMinimized(minimized) {
      if (!appLayout) return;
      appLayout.classList.toggle("sidebar-minimized", minimized);
      appLayout.classList.remove("workspace-nav-open");
      if (minimized) {
        if (workspaceNavigation) workspaceNavigation.classList.add("hidden");
      } else if (workspaceNavigationOpen) {
        if (workspaceNavigation) workspaceNavigation.classList.remove("hidden");
      }
      if (sidebarToggleBtn) {
        sidebarToggleBtn.textContent = minimized ? "›" : "‹";
        sidebarToggleBtn.setAttribute("aria-expanded", minimized ? "false" : "true");
        sidebarToggleBtn.setAttribute("aria-label", minimized ? "Expand sidebar" : "Minimize sidebar");
        sidebarToggleBtn.title = minimized ? "Expand sidebar (Ctrl+B)" : "Minimize sidebar (Ctrl+B)";
      }
      localStorage.setItem("sap_sidebar_minimized", minimized ? "1" : "0");
    }

    if (sidebarToggleBtn) {
      sidebarToggleBtn.addEventListener("click", () => {
        setSidebarMinimized(!appLayout.classList.contains("sidebar-minimized"));
      });
    }

    document.addEventListener("keydown", event => {
      const target = event.target;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "b") {
        event.preventDefault();
        setSidebarMinimized(!appLayout.classList.contains("sidebar-minimized"));
      }
    });

    function applyResponsiveSidebar() {
      if (window.innerWidth < 1100) {
        setSidebarMinimized(true);
      } else {
        setSidebarMinimized(localStorage.getItem("sap_sidebar_minimized") === "1");
      }
    }
    window.addEventListener("resize", applyResponsiveSidebar);
    applyResponsiveSidebar();

  function openWorkspaceNavigation() {
    if (appLayout && appLayout.classList.contains("sidebar-minimized")) {
      setSidebarMinimized(false);
    }
    workspaceNavigationOpen = true;
    sessionStorage.setItem("sap_workspace_nav_open", "1");
    if (workspaceNavigation) workspaceNavigation.classList.remove("hidden");
    if (workspacesBtn) {
      workspacesBtn.classList.add("active");
      workspacesBtn.setAttribute("aria-expanded", "true");
    }
    if (appLayout) appLayout.classList.add("workspace-nav-open");
    loadWorkspaceTreeFromBackend();
    updateBreadcrumb();
  }

  function closeWorkspaceNavigation() {
    workspaceNavigationOpen = false;
    sessionStorage.setItem("sap_workspace_nav_open", "0");
    if (workspaceNavigation) workspaceNavigation.classList.add("hidden");
    if (workspacesBtn) {
      workspacesBtn.classList.remove("active");
      workspacesBtn.setAttribute("aria-expanded", "false");
    }
    if (appLayout) appLayout.classList.remove("workspace-nav-open");
    updateBreadcrumb();
  }

  function toggleWorkspaceNavigation() {
    if (workspaceNavigationOpen) closeWorkspaceNavigation();
    else openWorkspaceNavigation();
  }

  async function loadDashboardsIntoWorkspace(ws, force = false) {
    if (!currentUserId || !window.DashboardApi) return;
    if (ws.dashboardsLoaded && !force) return;
    const cacheKey = `${currentUserId}:${ws.ws_id}`;
    const token = (dashboardRequestTokens.get(cacheKey) || 0) + 1;
    dashboardRequestTokens.set(cacheKey, token);
    ws.dashboards = ws.dashboards || [];
    ws.dashboardsLoading = true;
    renderWorkspaceTree();
    try {
      const data = await window.DashboardApi.list(currentUserId, ws.ws_id);
      if (dashboardRequestTokens.get(cacheKey) !== token) return;
      const dashboards = Array.isArray(data)
        ? data
        : Array.isArray(data && data.dashboards)
          ? data.dashboards
          : null;
      if (dashboards === null) throw new Error("Unexpected dashboard response");
      ws.dashboards = dashboards;
      ws.dashboard_count = dashboards.length;
      ws.dashboardsLoaded = true;
      ws.dashboardsError = null;
    } catch (error) {
      if (dashboardRequestTokens.get(cacheKey) !== token) return;
      ws.dashboards = [];
      ws.dashboardsError = error.message || "Could not load dashboards";
    } finally {
      if (dashboardRequestTokens.get(cacheKey) === token) {
        ws.dashboardsLoading = false;
        renderWorkspaceTree();
      }
    }
  }

  function refreshWorkspaceDashboards(wsId) {
    const workspace = workspaceTreeData.find(ws => Number(ws.ws_id) === Number(wsId));
    if (!workspace) {
      loadWorkspaceTreeFromBackend();
      return;
    }
    const cacheKey = `${currentUserId}:${workspace.ws_id}`;
    workspace.dashboardsLoaded = false;
    workspace.dashboardsError = null;
    dashboardRequestTokens.set(cacheKey, (dashboardRequestTokens.get(cacheKey) || 0) + 1);
    loadDashboardsIntoWorkspace(workspace, true);
  }

  window.refreshWorkspaceDashboards = refreshWorkspaceDashboards;

  function upsertWorkspaceDashboard(wsId, dashboard) {
    if (!dashboard || dashboard.dhbId == null) return;
    const workspace = workspaceTreeData.find(ws => Number(ws.ws_id) === Number(wsId));
    if (!workspace) {
      loadWorkspaceTreeFromBackend();
      return;
    }
    const normalized = {
      dhbId: Number(dashboard.dhbId),
      dhbName: dashboard.dhbName || `Dashboard ${dashboard.dhbId}`,
      dhbPrompt: dashboard.dhbPrompt || "",
      dhbStatus: dashboard.dhbStatus || "COMPLETED",
    };
    const dashboards = Array.isArray(workspace.dashboards) ? workspace.dashboards.slice() : [];
    const existingIndex = dashboards.findIndex(item => Number(item.dhbId) === normalized.dhbId);
    if (existingIndex >= 0) dashboards[existingIndex] = normalized;
    else dashboards.unshift(normalized);
    workspace.dashboards = dashboards;
    workspace.dashboard_count = dashboards.length;
    workspace.dashboardsLoaded = true;
    workspace.dashboardsError = null;
    workspace.dashboardsExpanded = true;
    renderWorkspaceTree();
  }

  window.upsertWorkspaceDashboard = upsertWorkspaceDashboard;

  async function loadWorkspaceTreeFromBackend() {
    if (!currentUserId || !workspaceProjectsTree) return;
    const requestToken = ++workspaceTreeRequestToken;
    try {
      const res = await fetch(`/api/v1/ws/tree/${currentUserId}`, { cache: "no-store" });
      if (requestToken !== workspaceTreeRequestToken) return;
      if (!res.ok) {
        workspaceProjectsTree.innerHTML = '<div class="workspace-section-empty">Could not load workspaces</div>';
        return;
      }
      const data = await res.json();
      if (requestToken !== workspaceTreeRequestToken) return;
      if (!data || !Array.isArray(data.workspaces)) {
        throw new Error("Unexpected workspace response");
      }

      const previousById = new Map(workspaceTreeData.map(w => [Number(w.ws_id), w]));
      const backendWorkspaces = data.workspaces.map(w => {
        const previous = previousById.get(Number(w.ws_id));
        const backendDashboards = Array.isArray(w.dashboards) ? w.dashboards : null;
        return {
          ...w,
          expanded: previous ? previous.expanded : (Number(w.ws_id) === currentWsId),
          dashboardsExpanded: previous ? previous.dashboardsExpanded === true : false,
          chatsExpanded: previous ? previous.chatsExpanded !== false : true,
          dashboardsLoaded: backendDashboards ? true : (previous ? previous.dashboardsLoaded === true : false),
          dashboardsLoading: previous ? previous.dashboardsLoading === true : false,
          dashboardsError: previous ? previous.dashboardsError || null : null,
          dashboards: backendDashboards || (previous && Array.isArray(previous.dashboards) ? previous.dashboards : [])
        };
      });

      // Keep newly created unsaved project visible until its first message is sent
      if (currentWsId && !backendWorkspaces.some(w => w.ws_id === currentWsId)) {
        backendWorkspaces.push({
          ws_id: currentWsId,
          ws_name: currentWsName || `Project ${currentWsId}`,
          expanded: true,
          chats: [],
          dashboardsExpanded: false,
          chatsExpanded: true,
          dashboardsLoaded: false,
          dashboards: []
        });
      }

      workspaceTreeData = backendWorkspaces;
      renderWorkspaceTree();
      workspaceTreeData.forEach(ws => {
        loadDashboardsIntoWorkspace(ws);
      });
    } catch (e) {
      if (requestToken !== workspaceTreeRequestToken) return;
      console.warn("Could not load workspace tree:", e);
      workspaceProjectsTree.innerHTML = '<div class="workspace-section-empty">Could not load workspaces</div>';
    }
  }

  // [WORKSPACE] Render workspace folders and independent Chats/Dashboards sections
  function renderWorkspaceTree() {
    if (!workspaceProjectsTree) return;
    workspaceProjectsTree.innerHTML = "";

    if (workspaceTreeData.length === 0) {
      workspaceProjectsTree.innerHTML = '<div class="workspace-section-empty">No workspaces available</div>';
      return;
    }

    workspaceTreeData.forEach(ws => {
      const isWsActive = currentWsId === ws.ws_id;
      ws.chatsExpanded = ws.chatsExpanded !== false;
      ws.dashboardsExpanded = ws.dashboardsExpanded === true;
      const projBox = document.createElement("div");
      projBox.className = "workspace-dropdown-item";

      const header = document.createElement("button");
      header.type = "button";
      header.className = `workspace-dropdown-header ${isWsActive ? "active" : ""}`;
      header.setAttribute("aria-expanded", ws.expanded ? "true" : "false");
      header.innerHTML = `
        <span class="workspace-folder-icon" aria-hidden="true">${ws.expanded ? "📂" : "📁"}</span>
        <span class="conv-item-title" title="${escapeHtml(ws.ws_name)}">${escapeHtml(ws.ws_name)}</span>
        <span class="workspace-dropdown-chevron">${ws.expanded ? "▾" : "▸"}</span>
      `;

      header.addEventListener("click", (e) => {
        e.stopPropagation();
        ws.expanded = !ws.expanded;
        currentWsId = Number(ws.ws_id);
        currentWsName = ws.ws_name;
        sessionStorage.setItem("sap_ws_id", String(currentWsId));
        sessionStorage.setItem("sap_ws_name", currentWsName);
        if (ws.expanded) loadDashboardsIntoWorkspace(ws);
        renderWorkspaceTree();
        updateBreadcrumb();
      });

      projBox.appendChild(header);

      if (ws.expanded) {
        const sections = document.createElement("div");
        sections.className = "workspace-selected-sections";

        const chatsSection = document.createElement("div");
        chatsSection.className = "workspace-sidebar-section";
        const chatsHeaderRow = document.createElement("div");
        chatsHeaderRow.className = "workspace-section-header-row";
        const chatsHeader = document.createElement("button");
        chatsHeader.type = "button";
        chatsHeader.className = "workspace-section-header";
        chatsHeader.setAttribute("aria-expanded", ws.chatsExpanded ? "true" : "false");
        const chatCount = Number.isInteger(Number(ws.chat_count))
          ? Number(ws.chat_count)
          : (Array.isArray(ws.chats) ? ws.chats.length : 0);
        chatsHeader.innerHTML = `<span>CHATS (${chatCount})</span><span class="workspace-section-chevron">${ws.chatsExpanded ? "▾" : "▸"}</span>`;
        chatsHeader.addEventListener("click", () => {
          ws.chatsExpanded = !ws.chatsExpanded;
          renderWorkspaceTree();
        });
        const createChatBtn = document.createElement("button");
        createChatBtn.type = "button";
        createChatBtn.className = "workspace-section-add";
        createChatBtn.textContent = "+";
        createChatBtn.title = "Create chat";
        createChatBtn.setAttribute("aria-label", `Create chat in ${ws.ws_name}`);
        createChatBtn.addEventListener("click", (event) => {
          event.stopPropagation();
          startNewWorkspaceChat(ws.ws_id, ws.ws_name);
        });
        chatsHeaderRow.append(chatsHeader, createChatBtn);
        chatsSection.appendChild(chatsHeaderRow);

        const chatList = document.createElement("div");
        chatList.className = "workspace-section-list workspace-chat-list";
        if (ws.chatsExpanded) {
          if (!ws.chats || ws.chats.length === 0) {
            chatList.innerHTML = '<div class="workspace-section-empty">No chats yet</div>';
          } else {
            ws.chats.forEach(c => {
              const chatRow = document.createElement("button");
              chatRow.type = "button";
              chatRow.className = `workspace-section-item ${isWsActive && currentChatId === c.chat_id ? "active" : ""}`;
              chatRow.innerHTML = '<span aria-hidden="true">💬</span><span class="workspace-item-title"></span>';
              chatRow.querySelector(".workspace-item-title").textContent = c.chat_title || `Chat ${c.chat_id}`;
              chatRow.addEventListener("click", () => openWorkspaceChat(ws, c));
              chatList.appendChild(chatRow);
            });
          }
        }
        chatsSection.appendChild(chatList);
        sections.appendChild(chatsSection);

        const dashboardsSection = document.createElement("div");
        dashboardsSection.className = "workspace-sidebar-section";
        const dashboardsHeaderRow = document.createElement("div");
        dashboardsHeaderRow.className = "workspace-section-header-row";
        const dashboardsHeader = document.createElement("button");
        dashboardsHeader.type = "button";
        dashboardsHeader.className = "workspace-section-header";
        dashboardsHeader.setAttribute("aria-expanded", ws.dashboardsExpanded ? "true" : "false");
        let dashboardCountText = "...";
        if (ws.dashboardsError) dashboardCountText = "—";
        else if (Number.isInteger(Number(ws.dashboard_count))) dashboardCountText = String(Number(ws.dashboard_count));
        else if (ws.dashboardsLoaded) dashboardCountText = String(Array.isArray(ws.dashboards) ? ws.dashboards.length : 0);
        dashboardsHeader.innerHTML = `<span>DASHBOARDS (${dashboardCountText})</span><span class="workspace-section-chevron">${ws.dashboardsExpanded ? "▾" : "▸"}</span>`;
        dashboardsHeader.addEventListener("click", () => {
          ws.dashboardsExpanded = !ws.dashboardsExpanded;
          if (ws.dashboardsExpanded) loadDashboardsIntoWorkspace(ws, true);
          renderWorkspaceTree();
        });
        const createDashboardBtn = document.createElement("button");
        createDashboardBtn.type = "button";
        createDashboardBtn.className = "workspace-section-add";
        createDashboardBtn.textContent = "+";
        createDashboardBtn.title = "Create dashboard";
        createDashboardBtn.setAttribute("aria-label", `Create dashboard in ${ws.ws_name}`);
        createDashboardBtn.addEventListener("click", (event) => {
          event.stopPropagation();
          if (window.DashboardManager) {
            window.DashboardManager.open(currentUserId, ws.ws_id, ws.ws_name);
            window.DashboardManager.requestCreate();
          }
        });
        dashboardsHeaderRow.append(dashboardsHeader, createDashboardBtn);
        dashboardsSection.appendChild(dashboardsHeaderRow);

        const dashboardList = document.createElement("div");
        dashboardList.className = "workspace-section-list workspace-dashboard-list";
        if (ws.dashboardsExpanded) {
          if (ws.dashboardsLoading) {
            dashboardList.innerHTML = '<div class="workspace-section-empty">Loading...</div>';
          } else if (ws.dashboardsError) {
            dashboardList.innerHTML = `<div class="workspace-section-empty">${escapeHtml(ws.dashboardsError)}</div>`;
          } else if (!ws.dashboards || ws.dashboards.length === 0) {
            dashboardList.innerHTML = '<div class="workspace-section-empty">No dashboards yet</div>';
          } else {
            ws.dashboards.forEach(dashboard => {
              const dashboardRow = document.createElement("button");
              dashboardRow.type = "button";
              dashboardRow.className = `workspace-section-item ${window.activeDashboardId === dashboard.dhbId ? "active" : ""}`;
              dashboardRow.innerHTML = '<span aria-hidden="true">📊</span><span class="workspace-item-title"></span>';
              dashboardRow.querySelector(".workspace-item-title").textContent = dashboard.dhbName || `Dashboard ${dashboard.dhbId}`;
              dashboardRow.addEventListener("click", () => {
                currentWsId = Number(ws.ws_id);
                currentWsName = ws.ws_name;
                currentChatId = null;
                currentChatTitle = null;
                sessionStorage.setItem("sap_ws_id", String(currentWsId));
                sessionStorage.setItem("sap_ws_name", currentWsName);
                sessionStorage.removeItem("sap_chat_title");
                if (window.DashboardManager) {
                  window.DashboardManager.open(currentUserId, currentWsId, currentWsName);
                  window.DashboardManager.openDashboard(dashboard.dhbId);
                }
                updateBreadcrumb(dashboard.dhbName || `Dashboard ${dashboard.dhbId}`);
                renderWorkspaceTree();
              });
              dashboardList.appendChild(dashboardRow);
            });
          }
        }
        dashboardsSection.appendChild(dashboardList);
        sections.appendChild(dashboardsSection);
        projBox.appendChild(sections);
      }

      workspaceProjectsTree.appendChild(projBox);
    });
  }

  // [WORKSPACE] Allocate next chat_id inside (u_id, ws_id) and reset chat window
  async function startNewWorkspaceChat(wsId, wsName) {
    stopListening();
    if (window.DashboardManager) window.DashboardManager.close();
    if (!currentUserId || workspaceChatCreationBusy) return;
    workspaceChatCreationBusy = true;

    currentWsId = Number(wsId);
    currentWsName = wsName;
    sessionStorage.setItem("sap_ws_id", String(currentWsId));
    sessionStorage.setItem("sap_ws_name", currentWsName);

    try {
      const res = await fetch(`/api/v1/ws/next_chat_id/${currentUserId}/${currentWsId}`);
      if (!res.ok) throw new Error("Failed to fetch next workspace chat ID");
      const data = await res.json();
      currentChatId = Number(data.chat_id);
    } catch (err) {
      workspaceChatCreationBusy = false;
      alert("Could not create the chat. Please try again.");
      return;
    }

    currentQuesId = 1;
    currentChatTitle = null;
    currentSessionId = `ws_${currentWsId}_chat_${currentChatId}`;
    updateBreadcrumb();

    sessionStorage.setItem("sap_chat_id", String(currentChatId));
    sessionStorage.setItem("sap_ques_id", "1");
    sessionStorage.removeItem("sap_chat_title");

    messagesList.innerHTML = "";
    emptyState.classList.remove("hidden");
    const workspace = workspaceTreeData.find(ws => Number(ws.ws_id) === currentWsId);
    if (workspace) {
      workspace.expanded = true;
      workspace.chatsExpanded = true;
      workspace.chats = Array.isArray(workspace.chats) ? workspace.chats : [];
      if (!workspace.chats.some(chat => Number(chat.chat_id) === currentChatId)) {
        workspace.chats.push({
          chat_id: currentChatId,
          chat_title: "New Chat",
          max_ques_id: 1,
          messages: []
        });
      }
    }
    renderConversationsList();
    renderWorkspaceTree();
    promptInput.value = "";
    promptInput.focus();
    workspaceChatCreationBusy = false;
  }

  // [WORKSPACE] Reopen a saved workspace chat and render its Q&A messages
  function openWorkspaceChat(ws, chatObj) {
    stopListening();
    if (window.DashboardManager) window.DashboardManager.close();
    currentWsId = Number(ws.ws_id);
    currentWsName = ws.ws_name;
    currentChatId = Number(chatObj.chat_id);
    currentQuesId = Number(chatObj.max_ques_id || 1);
    currentChatTitle = chatObj.chat_title || null;
    currentSessionId = `ws_${currentWsId}_chat_${currentChatId}`;

    sessionStorage.setItem("sap_ws_id", String(currentWsId));
    sessionStorage.setItem("sap_ws_name", currentWsName);
    sessionStorage.setItem("sap_chat_id", String(currentChatId));
    sessionStorage.setItem("sap_ques_id", String(currentQuesId));
    if (currentChatTitle) {
      sessionStorage.setItem("sap_chat_title", currentChatTitle);
    } else {
      sessionStorage.removeItem("sap_chat_title");
    }
    updateBreadcrumb();

    renderConversationsList();
    renderWorkspaceTree();

    messagesList.innerHTML = "";
    emptyState.classList.add("hidden");

    (chatObj.messages || []).forEach(msg => {
      if (msg.role === "user") {
        appendUserMessage(msg.text);
      } else {
        const row = document.createElement("div");
        row.className = "chat-row assistant";
        const bubble = document.createElement("div");
        bubble.className = "chat-bubble";

        const content = document.createElement("div");
        content.innerHTML = window.marked ? marked.parse(msg.text || "") : escapeHtml(msg.text || "");
        bubble.appendChild(content);

        if (msg.pdfContent) appendPdfDownloadButton(bubble, msg.pdfContent);

        if (msg.sql) {
          const excelBox = document.createElement("div");
          const dlBtn = document.createElement("button");
          dlBtn.className = "excel-download-btn";
          dlBtn.innerHTML = `<span>📥 Download Excel Report (.xlsx)</span>`;
          dlBtn.onclick = () => downloadExcel(msg.sql);
          excelBox.appendChild(dlBtn);
          bubble.appendChild(excelBox);
        }

        row.innerHTML = `<div class="chat-avatar">🤖</div>`;
        row.appendChild(bubble);
        messagesList.appendChild(row);
      }
    });

    scrollToBottom();
  }
  

  function createNewConversation() {
    stopListening();
    if (window.DashboardManager) window.DashboardManager.close();
    currentSessionId = "sess_" + Date.now();
    messagesList.innerHTML = "";
    emptyState.classList.remove("hidden");
    renderConversationsList();
    promptInput.value = "";
    promptInput.focus();
  }

  async function createBackendConversation() {
    stopListening();
    if (window.DashboardManager) window.DashboardManager.close();

    // [WORKSPACE] Exit workspace mode when clicking normal "New Conversation"
    currentWsId = null;
    currentWsName = null;
    sessionStorage.removeItem("sap_ws_id");
    sessionStorage.removeItem("sap_ws_name");
    renderWorkspaceTree();

    if (!currentUserId) {
      showLogin();
      return;
    }

    try {
      const res = await fetch(`/api/v1/next_chat_id/${currentUserId}`);
      if (!res.ok) throw new Error("Could not create a new chat");
      const data = await res.json();

      currentChatId = Number(data.chat_id);
      sessionStorage.setItem("sap_chat_id", String(currentChatId));
    } catch (err) {
      console.warn("New chat ID could not be obtained:", err);
    }

    currentQuesId = 1;
    currentChatTitle = null;
    sessionStorage.setItem("sap_ques_id", "1");
    sessionStorage.removeItem("sap_chat_title");
    createNewConversation();
  }

  function updateCurrentConversationTitle(title) {
    if (!title) return;

    const convs = getUserConversations();
    const conv = convs.find(c => c.id === currentSessionId);
    if (conv) {
      conv.title = title;
      conv.chatTitle = title;
      conv.backendChatId = currentChatId;
      saveUserConversations(convs);
      renderConversationsList();
    }
  }

  function appendMessageToSession(role, data) {
    // [WORKSPACE] Skip saving to localStorage Recent Chats when inside a Workspace project
    if (currentWsId) return;

    const convs = getUserConversations();
    let conv = convs.find(c => c.id === currentSessionId);
    if (!conv) {
      // First message creates new conversation title!
      const rawText = typeof data === "string" ? data : (data.text || "New Chat");
      const cleanTitle = rawText.length > 38 ? rawText.slice(0, 37).trim() + "..." : rawText.trim();
      const title = cleanTitle.charAt(0).toUpperCase() + cleanTitle.slice(1);

      conv = {
        id: currentSessionId,
        title: title,
        chatTitle: currentChatTitle,
        backendChatId: currentChatId,
        quesId: currentQuesId,
        createdAt: Date.now(),
        timeStr: formatTime(Date.now()),
        messages: []
      };
      convs.unshift(conv);
    } else {
      conv.chatTitle = currentChatTitle;
      conv.backendChatId = currentChatId;
      conv.quesId = currentQuesId;
    }

    if (role === "user") {
      conv.messages.push({ role: "user", text: typeof data === "string" ? data : data.text });
    } else {
      conv.messages.push({
        role: "assistant",
        text: data.text || "",
        visual: data.visual || null,
        sql: data.sql || null,
        pdfContent: data.pdfContent || null,
        followups: data.followups || []
      });
    }

    saveUserConversations(convs);
    renderConversationsList();
  }

  // --- 2. Password Visibility Toggle ---
  if (togglePasswordBtn && passwordInput) {
    togglePasswordBtn.addEventListener("click", () => {
      const isPassword = passwordInput.getAttribute("type") === "password";
      passwordInput.setAttribute("type", isPassword ? "text" : "password");
      togglePasswordBtn.textContent = isPassword ? "🙈" : "👁️";
    });
  }

  // --- 3. Authentication Gate ---
  function showApp() {
    loginScreen.classList.add("hidden");
    appScreen.classList.remove("hidden");
    if (sidebarUserName && currentUsername) {
      sidebarUserName.textContent = currentUsername.charAt(0).toUpperCase() + currentUsername.slice(1);
    }
    if (userAvatarInitial && currentUsername) {
      userAvatarInitial.textContent = currentUsername.charAt(0).toUpperCase();
    }
    try {
      renderConversationsList();
      if (workspaceNavigationOpen) openWorkspaceNavigation();
      else {
        closeWorkspaceNavigation();
        loadWorkspaceTreeFromBackend();
      }
      updateBreadcrumb();

    } catch (e) {
      console.warn("Error rendering conversations list", e);
    }
    createNewConversation();
  }

  function showLogin() {
    sessionStorage.removeItem("sap_user");
    sessionStorage.removeItem("sap_u_id");
    sessionStorage.removeItem("sap_chat_id");
    sessionStorage.removeItem("sap_ques_id");
    sessionStorage.removeItem("sap_chat_title");
    //Each of those lines clears temporary browser memory when a user logs out so the next person who logs in starts with a clean screen:
    sessionStorage.removeItem("sap_ws_id");
    sessionStorage.removeItem("sap_ws_name"); //When the user logs out
    currentWsId = null;
    currentWsName = null;
    workspaceTreeData = [];
    workspaceTreeRequestToken += 1;
    dashboardRequestTokens.clear();
    sessionStorage.setItem("sap_workspace_nav_open", "0");
    workspaceNavigationOpen = false;
    if (workspaceProjectsTree) workspaceProjectsTree.innerHTML = "";

    currentUsername = null;
    currentUserId = null;
    currentChatId = null;
    currentQuesId = 1;
    currentChatTitle = null;
    appScreen.classList.add("hidden");
    loginScreen.classList.remove("hidden");
    passwordInput.value = "";
    loginError.classList.add("hidden");
    if (conversationsList) conversationsList.innerHTML = "";
    if (convCountBadge) convCountBadge.textContent = "0";
  }

  loginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    loginError.classList.add("hidden");

    const u = usernameInput.value.trim();
    const p = passwordInput.value;

    if (!u || !p) {
      loginError.textContent = "Please enter both username and password.";
      loginError.classList.remove("hidden");
      return;
    }

    const submitBtn = document.getElementById("login-btn");
    submitBtn.disabled = true;
    submitBtn.innerHTML = `<span>Signing in...</span>`;

    try {
      const res = await fetch("/api/v1/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: u, password: p })
      });

      if (res.ok) {
        const data = await res.json();
        currentUsername = data.username || u;
        currentUserId = Number(data.U_ID);
        sessionStorage.setItem("sap_user", currentUsername);
        sessionStorage.setItem("sap_u_id", String(currentUserId));

        try {
          const chatRes = await fetch(`/api/v1/next_chat_id/${currentUserId}`);
          if (!chatRes.ok) throw new Error("Could not obtain backend chat ID");
          const chatData = await chatRes.json();
          currentChatId = Number(chatData.chat_id);
          currentQuesId = 1;
          currentChatTitle = null;
          sessionStorage.setItem("sap_chat_id", String(currentChatId));
          sessionStorage.setItem("sap_ques_id", "1");
          sessionStorage.removeItem("sap_chat_title");
        } catch (chatErr) {
          loginError.textContent = "Signed in, but could not initialize a chat.";
          loginError.classList.remove("hidden");
        }

        showApp();
      } else if (res.status === 401) {
        loginError.textContent = "Invalid username or password. Please try again.";
        loginError.classList.remove("hidden");
      } else {
        const err = await res.json().catch(() => ({}));
        loginError.textContent = err.detail || "Authentication error occurred.";
        loginError.classList.remove("hidden");
      }
    } catch (err) {
      loginError.textContent = "Cannot reach server. Ensure FastAPI backend is running.";
      loginError.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
      submitBtn.innerHTML = `<span>Sign In to Workspace</span><span class="btn-arrow">→</span>`;
    }
  });

  // --- 4. Logout & Clear Conversation ---
  logoutBtn.addEventListener("click", async () => {
    stopListening();
    try {
      await fetch("/api/v1/clear_conversation", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: "default" })
      });
    } catch (e) {}
    messagesList.innerHTML = "";
    emptyState.classList.remove("hidden");
    showLogin();
  });

  clearSessionBtn.addEventListener("click", async () => {
    try {
      await fetch("/api/v1/clear_cache", { method: "POST" });
    } catch (e) {}
    localStorage.removeItem(getStorageKey());
    createBackendConversation();
  });

  newChatBtn.addEventListener("click", () => {
    createBackendConversation();
  });

  // --- 5. Unified Prompt Submission ---
  function submitCurrentPrompt() {
    stopListening();
    const prompt = promptInput.value.trim();
    if (!prompt) return;
    promptInput.value = "";
    promptInput.style.height = "auto";
    handleUserMessage(prompt);
  }

  // --- 6. Quick-Start Prompt Cards ---
  starterCards.forEach(card => {
    card.addEventListener("click", () => {
      const promptText = card.getAttribute("data-prompt");
      if (promptText) {
        promptInput.value = promptText;
        submitCurrentPrompt();
      }
    });
  });

  // --- 7. Auto-Resizing Chat Textarea & Submission ---
  promptInput.addEventListener("input", () => {
    promptInput.style.height = "auto";
    promptInput.style.height = Math.min(promptInput.scrollHeight, 120) + "px";
  });

  promptInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submitCurrentPrompt();
    }
  });

  chatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    submitCurrentPrompt();
  });

  if (sendBtn) {
    sendBtn.addEventListener("click", (e) => {
      e.preventDefault();
      submitCurrentPrompt();
    });
  }

  // --- 7. Continuous Non-Stop Voice-to-Text with DSP Noise Cancellation ---
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  let recognition = null;
  let isListening = false;
  let committedTranscript = ""; // Remembers speech across breath pauses
  let audioStream = null;       // Active MediaStream with hardware noise suppression

  // Real-time SAP B1 / ERP Terminology Phonetic Auto-Correction
  const SAP_PHONETIC_REPLACEMENTS = [
    { re: /\b(cross|growth|gross)\s+(profit|profile|product|prove\s*it)\b/gi, sub: "gross profit" },
    { re: /\b(cross|growth)\s+margin\b/gi, sub: "gross margin" },
    { re: /\b(sub\s*hana|sapna|sep\s*hana|sap\s*hanna|sub\s*hannah)\b/gi, sub: "SAP HANA" },
    { re: /\b(where\s*house|wear\s*house|ware\s*houses|where\s*houses)\b/gi, sub: "warehouse" },
    { re: /\bgo\s*down\b/gi, sub: "godown" },
    { re: /\b(dock|dog|dark)\s+num(ber)?\b/gi, sub: "DocNum" },
    { re: /\b(dock|dog|dark)\s+entry\b/gi, sub: "DocEntry" },
    { re: /\bdoc\s+num\b/gi, sub: "DocNum" },
    { re: /\bdoc\s+entry\b/gi, sub: "DocEntry" },
    { re: /\b(g\s*s\s*t\s*i\s*n|just\s*in|testing|gst\s*in)\b/gi, sub: "GSTIN" },
    { re: /\bh\s*s\s*n(\s*code)?\b/gi, sub: "HSN" },
    { re: /\bp\s*a\s*n(\s*number|card)?\b/gi, sub: "PAN" },
    { re: /\b(good\s*rage|god\s*rage|god\s*rich)\b/gi, sub: "Godrej" },
    { re: /\b(we\s*won|veevo|v\s*e\s*e\s*v\s*o|we\s*bow)\b/gi, sub: "Vivo" },
    { re: /\b(some\s*sung|sam\s*sung)\b/gi, sub: "Samsung" },
    { re: /\b(havel|havels|howels)\b/gi, sub: "Havells" },
    { re: /\b(neck|net)\s+(sales?|sail)\b/gi, sub: "net sales" },
    { re: /\b(turn\s*over)\b/gi, sub: "turnover" },
    { re: /\b(out\s*standing)\b/gi, sub: "outstanding" },
    { re: /\b(in\s*voice|in\s*voices)\b/gi, sub: "invoice" },
    { re: /\b(p\s*and\s*l|p\s*&\s*l|profit\s*and\s*loss)\b/gi, sub: "P&L" },
    { re: /\b(year\s*to\s*date|y\s*o\s*y)\b/gi, sub: "YoY" },
    { re: /\b(month\s*to\s*date|m\s*o\s*m)\b/gi, sub: "MoM" },
    { re: /\b(top\s*selling)\b/gi, sub: "top selling" },
    { re: /\b(stock\s*value)\b/gi, sub: "stock value" },
    { re: /\b(stock\s*quantity|stock\s*count)\b/gi, sub: "stock quantity" }
  ];

  function correctSAPTerminology(text) {
    if (!text) return "";
    let cleaned = text;
    for (const rule of SAP_PHONETIC_REPLACEMENTS) {
      cleaned = cleaned.replace(rule.re, rule.sub);
    }
    return cleaned;
  }

  if (SpeechRecognition) {
    recognition = new SpeechRecognition();
    recognition.continuous = true;       // Stays on continuously!
    recognition.interimResults = true;   // Shows words live as you talk
    recognition.lang = "en-IN";          // Supports English (Indian & Global accents)

    recognition.onstart = () => {
      isListening = true;
      micBtn.classList.add("listening");
      micBtn.title = "Microphone is ON (Noise suppression active, click to stop or send)";
      promptInput.placeholder = "🎙️ Listening with noise suppression... speak at your pace";
      committedTranscript = promptInput.value.trim() ? promptInput.value.trim() + " " : "";
    };

    recognition.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; ++i) {
        if (event.results[i].isFinal) {
          committedTranscript += event.results[i][0].transcript + " ";
        } else {
          interim += event.results[i][0].transcript;
        }
      }
      const rawCombined = (committedTranscript + interim).trimStart();
      promptInput.value = correctSAPTerminology(rawCombined);
      promptInput.style.height = "auto";
      promptInput.style.height = Math.min(promptInput.scrollHeight, 120) + "px";
    };

    // If browser auto-pauses on silence, AUTO-RESTART so mic NEVER dies until user stops or sends!
    recognition.onend = () => {
      if (isListening) {
        try {
          committedTranscript = promptInput.value.trim() ? promptInput.value.trim() + " " : "";
          recognition.start();
        } catch (e) {
          // If restart was too fast, wait 100ms and retry
          setTimeout(() => {
            if (isListening) {
              try { recognition.start(); } catch (err) { stopListening(); }
            }
          }, 100);
        }
      } else {
        stopListening();
      }
    };

    recognition.onerror = (event) => {
      // Ignore 'no-speech' error: user was simply thinking or taking a pause!
      if (event.error === "no-speech") {
        return;
      }
      console.warn("Speech recognition notice:", event.error);
      stopListening();
    };
  }

  async function startListening() {
    if (!recognition) {
      alert("Voice-to-Text is supported in Google Chrome, Microsoft Edge, and Safari. Please use a supported browser.");
      return;
    }

    // Activate OS/Browser hardware DSP noise suppression, acoustic echo cancellation, and AGC
    if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
      try {
        if (!audioStream) {
          audioStream = await navigator.mediaDevices.getUserMedia({
            audio: {
              echoCancellation: true,
              noiseSuppression: true,
              autoGainControl: true
            }
          });
        }
      } catch (err) {
        console.warn("Hardware noise cancellation notice:", err);
      }
    }

    try {
      recognition.start();
    } catch (e) {
      stopListening();
    }
  }

  function stopListening() {
    isListening = false;
    if (micBtn) {
      micBtn.classList.remove("listening");
      micBtn.title = "Voice to Text (Click to speak)";
    }
    if (promptInput) {
      promptInput.placeholder = "Ask about sales, stock, customers, or click mic to speak...";
    }
    if (recognition) {
      try { recognition.stop(); } catch (e) {}
    }
    if (audioStream) {
      try {
        audioStream.getTracks().forEach(t => t.stop());
      } catch (e) {}
      audioStream = null;
    }
  }

  if (micBtn) {
    micBtn.addEventListener("click", () => {
      if (isListening) {
        stopListening();
      } else {
        startListening();
      }
    });
  }

  // --- 8. Core Message Flow & Thinking Animation ---
  function wantsExcel(text) {
    return /\b(excel|xlsx|sheet|spreadsheet)\b/i.test(text) ||
      (/\b(export|download|report)\b/i.test(text) && !wantsPdf(text));
  }

  function wantsPdf(text) {
    return /\bpdfs?\b|\bportable document(?: format)?\b/i.test(text);
  }

  function appendPdfDownloadButton(container, content) {
    if (!content || !content.trim()) return;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "pdf-download-btn";
    button.textContent = "📑 Download PDF Report (.pdf)";
    button.addEventListener("click", () => downloadPdf(content));
    container.appendChild(button);
  }

  function appendUserMessage(text) {
    emptyState.classList.add("hidden");

    const row = document.createElement("div");
    row.className = "chat-row user";
    row.innerHTML = `
      <div class="chat-bubble">${escapeHtml(text)}</div>
      <div class="chat-avatar">👤</div>
    `;
    messagesList.appendChild(row);
    scrollToBottom();
  }

  async function handleUserMessage(userPrompt) {
    appendUserMessage(userPrompt);
    appendMessageToSession("user", userPrompt);

    // Create assistant response container with ChatGPT-style Animated Thinking Card
    const msgId = "msg_" + Date.now();
    const row = document.createElement("div");
    row.className = "chat-row assistant";
    row.innerHTML = `
      <div class="chat-avatar">🤖</div>
      <div class="chat-bubble" id="${msgId}">
        <div class="thinking-card" id="thinking_${msgId}">
          <div class="thinking-header">
            <div class="thinking-spinner">
              <span class="thinking-sparkle">✦</span>
            </div>
            <span class="thinking-label">Thinking & querying SAP HANA...</span>
          </div>
          <div class="thinking-step" id="thinking_step_${msgId}">🧠 Analyzing business intent & rules...</div>
          <div class="thinking-shimmer-bar"></div>
        </div>
      </div>
    `;
    messagesList.appendChild(row);
    scrollToBottom();

    // Rotate intelligent thinking steps every 2.2 seconds
    const thinkingSteps = [
      "🧠 Analyzing business intent & rules...",
      "🔍 Checking SAP HANA table joins & UDFs...",
      "⚡ Querying real-time enterprise database...",
      "📊 Synthesizing insights..."
    ];
    let stepIndex = 0;
    const stepEl = document.getElementById(`thinking_step_${msgId}`);
    const thinkingInterval = setInterval(() => {
      stepIndex = (stepIndex + 1) % thinkingSteps.length;
      if (stepEl) {
        stepEl.style.opacity = "0";
        setTimeout(() => {
          if (stepEl) {
            stepEl.textContent = thinkingSteps[stepIndex];
            stepEl.style.opacity = "1";
          }
        }, 150);
      }
    }, 2200);

    const bubbleEl = document.getElementById(msgId);
    let fullResponse = "";
    let capturedSql = null;
    let capturedVisual = null;
    let capturedPdfContent = null;
    let hasError = false;
    let hasStartedStreaming = false;
    let isClarification = false;

    // Containers inside the bubble (SQL and Metrics containers are completely omitted for a clean UI!)
    const contentContainer = document.createElement("div");
    const chartContainer = document.createElement("div");
    const excelContainer = document.createElement("div");
    const pdfContainer = document.createElement("div");
    const followupsContainer = document.createElement("div");

    try {
      if (!currentUserId || !currentChatId) {
        throw new Error("Missing login or chat session. Please sign in again.");
      }

      const response = await fetch("/api/v1/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question: userPrompt,
          u_id: currentUserId,
          chat_id: currentChatId,
          ques_id: currentQuesId,
          chat_title: currentChatTitle,
          // [WORKSPACE] Routes turn to AI_WS_CONVERSATIONS in middleware_3.py when set
          ws_id: currentWsId,
          ws_name: currentWsName
        })
      });

      if (!response.ok) {
        throw new Error(`Server returned status ${response.status}`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop();

        for (const line of lines) {
          if (!line.trim()) continue;
          try {
            const chunk = JSON.parse(line);

            if (chunk.type === "metadata") {
              // Captured in memory for Excel download, but NOT displayed in UI
              capturedSql = chunk.sql;
            } else if (chunk.type === "pdf_content") {
              capturedPdfContent = chunk.content;
            } else if (chunk.type === "chunk") {
              // First word arrives: clear thinking animation!
              if (!hasStartedStreaming) {
                hasStartedStreaming = true;
                clearInterval(thinkingInterval);
                bubbleEl.innerHTML = "";
                bubbleEl.appendChild(contentContainer);
                bubbleEl.appendChild(chartContainer);
                bubbleEl.appendChild(excelContainer);
                bubbleEl.appendChild(pdfContainer);
                bubbleEl.appendChild(followupsContainer);
              }

              fullResponse += chunk.text;
              contentContainer.innerHTML = window.marked ? marked.parse(fullResponse) : escapeHtml(fullResponse);
              scrollToBottom();
            } else if (chunk.type === "visual") {
              capturedVisual = chunk.visual;
              renderVisualChart(chartContainer, capturedVisual);
            } else if (chunk.type === "chat_title") {
              currentChatTitle = chunk.title || null;
              if (currentChatTitle) {
                sessionStorage.setItem("sap_chat_title", currentChatTitle);
              } else {
                sessionStorage.removeItem("sap_chat_title");
              }
             // updateCurrentConversationTitle(currentChatTitle);
             // [WORKSPACE] Refresh sidebar Workspace tree if in a project; otherwise update Recent Chat title
            if (currentWsId) {
              loadWorkspaceTreeFromBackend();
            } else {
              updateCurrentConversationTitle(currentChatTitle);
            }
            } else if (chunk.type === "clarification_menu") {
              isClarification = true;
              if (!hasStartedStreaming) {
                hasStartedStreaming = true;
                clearInterval(thinkingInterval);
                bubbleEl.innerHTML = "";
                bubbleEl.appendChild(contentContainer);
                bubbleEl.appendChild(chartContainer);
                bubbleEl.appendChild(excelContainer);
                bubbleEl.appendChild(pdfContainer);
                bubbleEl.appendChild(followupsContainer);
              }
              contentContainer.innerHTML = `<div style="color: var(--accent); font-weight: 600; margin-bottom: 8px;">${escapeHtml(chunk.message || 'Please clarify:')}</div>`;
              if (chunk.options && chunk.options.length) {
                const optRow = document.createElement("div");
                optRow.className = "followups-wrapper";
                chunk.options.forEach(opt => {
                  const btn = document.createElement("button");
                  btn.className = "followup-btn";
                  btn.textContent = opt;
                  btn.onclick = () => handleUserMessage(`${userPrompt} (Use exactly: ${opt})`);
                  optRow.appendChild(btn);
                });
                followupsContainer.appendChild(optRow);
              }
            } else if (chunk.type === "metrics") {
              // Silently log to console for debugging, completely hidden from users!
              console.log("Telemetry metrics:", chunk);
            } else if (chunk.type === "error") {
              hasError = true;
              clearInterval(thinkingInterval);
              bubbleEl.innerHTML = `<div class="login-error-alert">${escapeHtml(chunk.text)}</div>`;
            }
          } catch (e) {
            console.error("Error parsing NDJSON chunk", e);
          }
        }
      }

      clearInterval(thinkingInterval);

      if (!hasError && !isClarification) {

        currentQuesId += 1;
        sessionStorage.setItem("sap_ques_id", String(currentQuesId));
        if (!currentWsId) {
          const convs = getUserConversations();
          const conv = convs.find(c => c.id === currentSessionId);
          if (conv) {
            conv.quesId = currentQuesId;
            conv.backendChatId = currentChatId;
            conv.chatTitle = currentChatTitle;
            saveUserConversations(convs);
          }
        }
      }

      //   const convs = getUserConversations();
      //   const conv = convs.find(c => c.id === currentSessionId);
      //   if (conv) {
      //     conv.quesId = currentQuesId;
      //     conv.backendChatId = currentChatId;
      //     conv.chatTitle = currentChatTitle;
      //     saveUserConversations(convs);
      //   }
      // }

      // Post-process response: Parse follow-up buttons ([BUTTON])
      if (!hasError && fullResponse) {
        const rawLines = fullResponse.split("\n");
        const cleanLines = [];
        const followups = [];

        for (const line of rawLines) {
          if (line.includes("[BUTTON]")) {
            followups.push(line.replace("[BUTTON]", "").trim());
          } else {
            cleanLines.push(line);
          }
        }

        fullResponse = cleanLines.join("\n").trim();
        contentContainer.innerHTML = window.marked ? marked.parse(fullResponse) : escapeHtml(fullResponse);

        if (followups.length > 0) {
          const wrap = document.createElement("div");
          wrap.className = "followups-wrapper";
          followups.forEach(f => {
            const b = document.createElement("button");
            b.className = "followup-btn";
            b.textContent = f;
            b.onclick = () => handleUserMessage(f);
            wrap.appendChild(b);
          });
          followupsContainer.appendChild(wrap);
        }

        // Add Excel download button when the request asks for a spreadsheet.
        const explicitlyWantsExcel = /\b(excel|xlsx|sheet|spreadsheet)\b/i.test(userPrompt);
        if (capturedSql && wantsExcel(userPrompt) && (!capturedPdfContent || explicitlyWantsExcel)) {
          const dlBtn = document.createElement("button");
          dlBtn.className = "excel-download-btn";
          dlBtn.innerHTML = `<span>📥 Download Excel Report (.xlsx)</span>`;
          dlBtn.onclick = () => downloadExcel(capturedSql);
          excelContainer.appendChild(dlBtn);
        }

        if (capturedPdfContent) {
          appendPdfDownloadButton(pdfContainer, capturedPdfContent);
        }

        // Persist completed assistant response in active conversation
        appendMessageToSession("assistant", {
          text: fullResponse,
          visual: capturedVisual,
          sql: capturedSql,
          pdfContent: capturedPdfContent,
          followups: followups
        });
      }

    } catch (err) {
      clearInterval(thinkingInterval);
      bubbleEl.innerHTML = `<div class="login-error-alert">Connection Error: ${escapeHtml(err.message)}</div>`;
    }

    scrollToBottom();
  }

  // --- 9. Plotly Visual Rendering (Permanent Dark Palette) ---
  function renderVisualChart(container, visual) {
    if (!visual || !window.Plotly) return;
    const themeStyles = getComputedStyle(document.documentElement);
    const theme = {
      primary: themeStyles.getPropertyValue("--primary").trim(),
      primaryTint: themeStyles.getPropertyValue("--primary-tint").trim(),
      surface: themeStyles.getPropertyValue("--surface").trim(),
      secondaryText: themeStyles.getPropertyValue("--secondary-text").trim(),
      border: themeStyles.getPropertyValue("--border").trim()
    };

    let charts = Array.isArray(visual.charts) ? visual.charts : [];
    if (!charts.length && visual.chart) charts = [visual.chart];
    if (!charts.length && visual.plotly_fig) charts = [{ plotly_fig: visual.plotly_fig }];

    charts.forEach(chart => {
      if (!chart || !chart.plotly_fig) return;

      const chartDivId = "chart_" + Math.random().toString(36).substring(2, 9);
      const chartWrapper = document.createElement("div");
      chartWrapper.className = "chart-container";
      chartWrapper.innerHTML = `<div id="${chartDivId}" style="width: 100%; min-height: 380px;"></div>`;
      container.appendChild(chartWrapper);

      const fig = chart.plotly_fig;
      if (fig.layout) {
        fig.layout.font = { color: theme.primary, family: "Manrope, Inter, sans-serif" };
        fig.layout.paper_bgcolor = "var(--primary)";
        fig.layout.plot_bgcolor = "var(--primary)";
        if (!fig.layout.hoverlabel) {
          fig.layout.hoverlabel = {
            bgcolor: theme.primary,
            font: { color: theme.surface, family: "Manrope, Inter, sans-serif", size: 13 },
            bordercolor: theme.border
          };
        }
        if (fig.layout.xaxis) {
          fig.layout.xaxis.gridcolor = theme.primaryTint;
          fig.layout.xaxis.color = theme.secondaryText;
        }
        if (fig.layout.yaxis) {
          fig.layout.yaxis.gridcolor = theme.primaryTint;
          fig.layout.yaxis.color = theme.secondaryText;
        }
      }

      Plotly.newPlot(chartDivId, fig.data, fig.layout, { responsive: true, displayModeBar: false });
      activeCharts.push(chartDivId);
    });

    scrollToBottom();
  }

  // --- 10. Excel Downloader ---
  async function downloadExcel(sql) {
    try {
      const res = await fetch("/api/v1/export_excel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          sql,
          filename: `Chat_Bot_Report_${new Date().toISOString().slice(0, 10)}.xlsx`
        })
      });

      if (!res.ok) throw new Error("Excel export failed");

      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `Chat_Bot_Report_${new Date().toISOString().slice(0, 10)}.xlsx`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      window.URL.revokeObjectURL(url);
    } catch (e) {
      alert("Failed to export Excel report: " + e.message);
    }
  }

  async function downloadPdf(content) {
    try {
      const res = await fetch("/api/v1/export_pdf", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          content,
          filename: `Chat_Bot_Report_${new Date().toISOString().slice(0, 10)}.pdf`
        })
      });

      if (!res.ok) {
        const responseText = await res.text();
        let message = responseText || "PDF export failed";
        try {
          const error = JSON.parse(responseText);
          message = error.detail || message;
        } catch (_parseError) {}
        throw new Error(message);
      }

      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `Chat_Bot_Report_${new Date().toISOString().slice(0, 10)}.pdf`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      window.URL.revokeObjectURL(url);
    } catch (error) {
      alert("Failed to export PDF report: " + error.message);
    }
  }

  function scrollToBottom() {
    messagesContainer.scrollTop = messagesContainer.scrollHeight;
  }

  function escapeHtml(str) {
    if (!str) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  // --- 11. Initial App Boot (Runs after all listeners are registered!) ---
  if (currentUsername && currentUserId && currentChatId) {
    showApp();
  } else {
    showLogin();
  }
});