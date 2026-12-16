(function () {
  window.DashboardApi = {
    async list(userId, workspaceId) {
      const response = await fetch(`/api/v1/dashboards/${userId}/${workspaceId}`, {
        cache: "no-store"
      });
      if (!response.ok) throw new Error(await response.text());
      return response.json();
    },

    async create(userId, workspaceId, dashboardName, prompt) {
      const response = await fetch("/api/v1/dashboards/create", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          u_id: userId,
          ws_id: workspaceId,
          dhb_name: dashboardName,
          dhb_prompt: prompt
        })
      });
      if (!response.ok) throw new Error(await response.text());
      return response.json();
    },

    async open(userId, workspaceId, dashboardId) {
      const response = await fetch(
        `/api/v1/dashboards/${userId}/${workspaceId}/${dashboardId}`
      );
      if (!response.ok) throw new Error(await response.text());
      return response.json();
    },

    async saved(userId, workspaceId, dashboardId) {
      const response = await fetch(
        `/api/v1/dashboards/${userId}/${workspaceId}/${dashboardId}/saved`
      );
      if (!response.ok) throw new Error(await response.text());
      return response.json();
    },

    async refresh(userId, workspaceId, dashboardId, signal) {
      const response = await fetch(
        `/api/v1/dashboards/${userId}/${workspaceId}/${dashboardId}/refresh`,
        { method: "POST", signal }
      );
      if (!response.ok) throw new Error(await response.text());
      return response.json();
    }
  };
})();
