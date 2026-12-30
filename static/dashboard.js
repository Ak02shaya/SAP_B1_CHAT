(function () {
  const allowedTypes = new Set(["kpi", "chart", "table", "text"]);
  const allowedCharts = new Set(["bar", "line", "pie", "doughnut"]);

  function escapeText(value) {
    const node = document.createElement("span");
    node.textContent = value == null ? "" : String(value);
    return node.innerHTML;
  }

  function formatValue(value, format) {
    if (value == null) return "—";
    const number = Number(value);
    if (format === "currency" && Number.isFinite(number)) {
      if (Math.abs(number) >= 10000000) return `₹${(number / 10000000).toFixed(2).replace(/\.?0+$/, "")} Cr`;
      if (Math.abs(number) >= 100000) return `₹${(number / 100000).toFixed(2).replace(/\.?0+$/, "")} L`;
      if (Math.abs(number) >= 1000) return `₹${number.toLocaleString("en-IN")}`;
    }
    if (format === "number" && Number.isFinite(number)) {
      return number.toLocaleString("en-IN");
    }
    if (format === "currency" && Number.isFinite(number)) {
      return `₹${number.toLocaleString("en-IN")}`;
    }
    if (format === "percentage" && Number.isFinite(number)) {
      return `${number.toLocaleString("en-IN")}%`;
    }
    return String(value);
  }

  function animateNumber(element, value, format) {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      element.textContent = formatValue(value, format);
      return;
    }
    const number = Number(value);
    if (!Number.isFinite(number)) {
      element.textContent = formatValue(value, format);
      return;
    }
    const start = performance.now();
    const duration = 600;
    function frame(now) {
      const progress = Math.min(1, (now - start) / duration);
      const current = number * (1 - Math.pow(1 - progress, 3));
      element.textContent = formatValue(current, format);
      if (progress < 1) requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }

  function getResultData(queryResults, queryId) {
    const result = queryResults[String(queryId)];
    if (!result || result.status !== "SUCCESS") return null;
    if (result.data && Array.isArray(result.data.data)) return result.data.data;
    return result.data;
  }

  function setCardSpan(card, span) {
    card.classList.remove(
      "dashboard-span-3",
      "dashboard-span-4",
      "dashboard-span-5",
      "dashboard-span-6",
      "dashboard-span-7",
      "dashboard-span-8",
      "dashboard-span-12"
    );
    card.classList.add(`dashboard-span-${span}`);
  }

  function balanceDashboardGrid(grid) {
    const cards = Array.from(grid.children);
    const kpiCards = cards.filter(card => card.classList.contains("dashboard-component-kpi"));
    if (kpiCards.length) {
      let idx = 0;
      while (idx < kpiCards.length) {
        const remaining = kpiCards.length - idx;
        const perRow = remaining === 1 ? 1 : remaining === 2 ? 2 : remaining === 3 ? 3 : 4;
        const span = Math.floor(12 / perRow);
        for (let k = 0; k < perRow; k++) {
          setCardSpan(kpiCards[idx + k], span);
        }
        idx += perRow;
      }
    }

    const bodyCards = cards.filter(card => !card.classList.contains("dashboard-component-kpi"));
    let i = 0;
    while (i < bodyCards.length) {
      const current = bodyCards[i];
      const currentLayout = current.dataset.layout || "wide";
      const next = bodyCards[i + 1];
      const nextLayout = next ? (next.dataset.layout || "wide") : null;

      if (currentLayout === "full" || current.classList.contains("dashboard-component-text")) {
        setCardSpan(current, 12);
        i += 1;
        continue;
      }

      if (next && nextLayout !== "full" && !next.classList.contains("dashboard-component-text")) {
        if (currentLayout === "wide" && nextLayout === "compact") {
          setCardSpan(current, 8);
          setCardSpan(next, 4);
        } else if (currentLayout === "compact" && nextLayout === "wide") {
          setCardSpan(current, 4);
          setCardSpan(next, 8);
        } else {
          setCardSpan(current, 6);
          setCardSpan(next, 6);
        }
        i += 2;
        continue;
      }

      setCardSpan(current, 12);
      i += 1;
    }
  }

  window.DashboardRenderer = {
    render(container, dashboardJson, queryResults) {
      if (!container) return;
      window.DashboardCharts.disposeAll();
      container.innerHTML = "";

      let dashboard;
      try {
        dashboard = typeof dashboardJson === "string" ? JSON.parse(dashboardJson) : dashboardJson;
      } catch (error) {
        container.innerHTML = '<div class="dashboard-error">Saved dashboard JSON is invalid.</div>';
        return;
      }

      if (!dashboard || !Array.isArray(dashboard.components)) {
        container.innerHTML = '<div class="dashboard-error">Dashboard components are unavailable.</div>';
        return;
      }

      const grid = document.createElement("div");
      grid.className = "dashboard-grid";
      container.appendChild(grid);

      const tableInstances = [];
      const kpiInstances = [];
      const kpiCount = dashboard.components.filter(component =>
        component && component.type === "kpi"
      ).length;
      let activeSelection = null;

      const filterBar = document.createElement("div");
      filterBar.className = "dashboard-filter-bar hidden";
      filterBar.innerHTML = `
        <span class="dashboard-filter-label">Filtered by</span>
        <span class="dashboard-filter-value"></span>
        <button type="button" class="dashboard-filter-clear">Clear filter</button>`;
      grid.before(filterBar);

      function applySelection(value) {
        activeSelection = value == null || value === "" ? null : String(value);
        if (activeSelection) {
          filterBar.querySelector(".dashboard-filter-value").textContent = activeSelection;
          filterBar.classList.remove("hidden");
        } else {
          filterBar.classList.add("hidden");
        }

        tableInstances.forEach(instance => {
          const visibleRows = activeSelection
            ? instance.rows.filter(row => Object.values(row).some(item =>
                String(item ?? "").trim() === activeSelection
              ))
            : instance.rows;

          instance.tbody.innerHTML = visibleRows.map(row =>
            `<tr class="${activeSelection ? "dashboard-row-selected" : ""}" data-selection="${escapeText(
              Object.values(row).find(item => String(item ?? "").trim() === activeSelection) ?? ""
            )}">${instance.columns.map(column =>
              `<td>${escapeText(formatValue(row[column.field], column.format))}</td>`
            ).join("")}</tr>`
          ).join("") || '<tr><td class="dashboard-table-empty" colspan="' +
            instance.columns.length + '">No matching records</td></tr>';

          attachTableRowInteraction(instance.tbody, visibleRows, instance.columns, applySelection);
          instance.table.classList.toggle("dashboard-table-filtered", !!activeSelection);
        });

        kpiInstances.forEach(instance => {
          const matchingRow = activeSelection
            ? instance.rows.find(row => Object.values(row).some(item =>
                String(item ?? "").trim() === activeSelection
              ))
            : null;
          const row = matchingRow || (Array.isArray(instance.rows) ? instance.rows[0] : instance.rows);
          instance.value.textContent = formatValue(row && row[instance.field], instance.format);
        });
      }

      filterBar.querySelector(".dashboard-filter-clear").addEventListener("click", () => applySelection(null));

      function attachTableRowInteraction(tbody, rows, columns, applySelection) {
        tbody.querySelectorAll("tr").forEach((tr, index) => {
          if (!rows[index]) return;
          tr.tabIndex = 0;
          tr.addEventListener("click", () => {
            const row = rows[index];
            const firstField = columns[0] && columns[0].field;
            applySelection(firstField ? row[firstField] : Object.values(row)[0]);
          });
          tr.addEventListener("keydown", event => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              tr.click();
            }
          });
        });
      }

      dashboard.components.forEach(component => {
        if (!component || typeof component !== "object") return;
        if (!allowedTypes.has(component.type)) return;
        const card = document.createElement("section");
        card.className = `dashboard-component dashboard-component-${component.type}`;
        card.dataset.componentId = String(component.id || "");

        if (component.type === "text") {
          card.dataset.layout = "full";
          card.innerHTML = `
            <h3>${escapeText(component.title || "Insight")}</h3>
            <p>${escapeText(component.insight || "")}</p>`;
          grid.appendChild(card);
          return;
        }

        const data = getResultData(queryResults, component.queryId);
        if (data == null) {
          card.innerHTML = `<h3>${escapeText(component.title || "")}</h3><p class="dashboard-unavailable">Query data unavailable</p>`;
          card.classList.add("dashboard-widget-error");
          const retry = document.createElement("button");
          retry.type = "button";
          retry.textContent = "Retry";
          retry.addEventListener("click", () => {
            const refreshButton = document.getElementById("dashboard-refresh-btn");
            if (refreshButton) refreshButton.click();
          });
          card.appendChild(retry);
          grid.appendChild(card);
          return;
        }

        if (component.type === "kpi") {
          const row = Array.isArray(data) ? data[0] : data;
          card.classList.add(kpiCount === 3 ? "dashboard-kpi-count-3" : "dashboard-kpi-count-4");
          const accentIndex = kpiInstances.length % 4;
          card.classList.add(`dashboard-kpi-accent-${accentIndex}`);
          card.tabIndex = 0;
          card.setAttribute("role", "button");
          card.setAttribute("aria-label", `KPI ${component.title || ""}`);
          card.innerHTML = `
            <div class="dashboard-kpi-top">
              <h3>${escapeText(component.title || "")}</h3>
              <span class="dashboard-kpi-pulse"></span>
            </div>
            <div class="dashboard-kpi-value">${escapeText(formatValue(row && row[component.field], component.format))}</div>
            ${component.subtitle ? `<div class="dashboard-kpi-subtitle">${escapeText(component.subtitle)}</div>` : ""}
            <div class="dashboard-kpi-spark"><span></span><span></span><span></span><span></span><span></span></div>`;
          grid.appendChild(card);
          animateNumber(
            card.querySelector(".dashboard-kpi-value"),
            row && row[component.field],
            component.format
          );
          kpiInstances.push({
            rows: Array.isArray(data) ? data : [data],
            field: component.field,
            format: component.format,
            value: card.querySelector(".dashboard-kpi-value")
          });
          card.addEventListener("click", () => {
            if (Array.isArray(data) && data.length > 1) applySelection(String(data[0][Object.keys(data[0])[0]] ?? ""));
          });
          return;
        }

        if (component.type === "chart") {
          if (!allowedCharts.has(component.chartType)) return;
          const resolvedLayout = component.layout || (
            (component.chartType === "pie" || component.chartType === "doughnut")
              ? "compact"
              : (component.chartType === "line" ? "full" : "wide")
          );
          card.dataset.layout = resolvedLayout;
          if (resolvedLayout === "wide") card.classList.add("dashboard-component-wide");
          if (resolvedLayout === "full") card.classList.add("dashboard-component-full");
          if (resolvedLayout === "compact") card.classList.add("dashboard-component-compact");
          card.innerHTML = `
            <div class="dashboard-card-heading">
              <h3>${escapeText(component.title || "")}</h3>
              ${component.description ? `<p>${escapeText(component.description)}</p>` : ""}
            </div>
            <div class="dashboard-chart"></div>`;
          grid.appendChild(card);
          const chartContainer = card.querySelector(".dashboard-chart");
          window.DashboardCharts.render(
            chartContainer,
            component.chartType,
            component.title,
            component.xAxisField,
            component.series || [],
            data,
            selectedValue => applySelection(selectedValue),
            {
              orientation: component.orientation,
              displayLimit: component.displayLimit,
              truncateLabels: component.truncateLabels,
              height: component.height
            }
          );
          return;
        }

        if (component.type === "table") {
          const rows = Array.isArray(data) ? data : [data];
          const columns = Array.isArray(component.columns) ? component.columns : [];
          const resolvedLayout = component.layout || "full";
          card.dataset.layout = resolvedLayout;
          if (resolvedLayout === "wide") card.classList.add("dashboard-component-wide");
          if (resolvedLayout === "full") card.classList.add("dashboard-component-full");
          if (resolvedLayout === "compact") card.classList.add("dashboard-component-compact");
          card.innerHTML = `
            <div class="dashboard-card-heading">
              <h3>${escapeText(component.title || "")}</h3>
              ${component.description ? `<p>${escapeText(component.description)}</p>` : ""}
            </div>`;
          const table = document.createElement("table");
          table.className = "dashboard-table";
          const thead = document.createElement("thead");
          const tbody = document.createElement("tbody");
          thead.innerHTML = `<tr>${columns.map(column =>
            `<th>${escapeText(column.label || column.title || column.field)}</th>`
          ).join("")}</tr>`;
          tbody.innerHTML = rows.map(row =>
            `<tr>${columns.map(column =>
              `<td>${escapeText(formatValue(row[column.field], column.format))}</td>`
            ).join("")}</tr>`
          ).join("");
          table.appendChild(thead);
          table.appendChild(tbody);
          attachTableRowInteraction(tbody, rows, columns, applySelection);
          card.appendChild(table);
          grid.appendChild(card);
          tableInstances.push({ table, tbody, rows, columns });
        }
      });

      balanceDashboardGrid(grid);
      requestAnimationFrame(() => window.DashboardCharts.resize());
    }
  };
})();