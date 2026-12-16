(function () {
  const instances = [];

  function normalizeMonthLabel(value) {
    if (value == null) return "";
    const text = String(value).trim();
    let match = text.match(/^(\d{4})[-/](\d{1,2})$/);
    if (match) {
      const year = Number(match[1]);
      const month = Number(match[2]);
      if (month >= 1 && month <= 12) {
        return new Date(year, month - 1, 1).toLocaleString("en-US", { month: "short", year: "numeric" });
      }
    }
    match = text.match(/^(\d{4})(\d{2})$/);
    if (match) {
      const year = Number(match[1]);
      const month = Number(match[2]);
      if (month >= 1 && month <= 12) {
        return new Date(year, month - 1, 1).toLocaleString("en-US", { month: "short", year: "numeric" });
      }
    }
    if (/^\d{4}-0$/.test(text)) return "Invalid month";
    return text;
  }

  function monthSortKey(value) {
    const text = String(value ?? "").trim();
    let match = text.match(/^(\d{4})[-/](\d{1,2})$/);
    if (match) return Number(match[1]) * 100 + Number(match[2]);
    match = text.match(/^(\d{4})(\d{2})$/);
    if (match) return Number(match[1]) * 100 + Number(match[2]);
    return null;
  }

  window.DashboardCharts = {
    disposeAll() {
      instances.forEach(instance => instance.dispose());
      instances.length = 0;
    },

    render(container, chartType, title, xAxisField, series, queryData, onSelect, options = {}) {
      if (!window.echarts || !container) return;
      if (Number.isFinite(Number(options.height)) && Number(options.height) > 180) {
        container.style.height = `${Number(options.height)}px`;
      }
      const instance = window.echarts.init(container);
      instances.push(instance);
      const themeStyles = getComputedStyle(document.documentElement);
      const theme = {
        primary: themeStyles.getPropertyValue("--primary").trim(),
        primaryTint: themeStyles.getPropertyValue("--primary-tint").trim(),
        surface: themeStyles.getPropertyValue("--surface").trim(),
        surfaceSoft: themeStyles.getPropertyValue("--surface-soft").trim(),
        border: themeStyles.getPropertyValue("--border").trim(),
        secondaryText: themeStyles.getPropertyValue("--secondary-text").trim(),
        info: themeStyles.getPropertyValue("--info").trim(),
        success: themeStyles.getPropertyValue("--success").trim(),
        warning: themeStyles.getPropertyValue("--warning").trim(),
        danger: themeStyles.getPropertyValue("--danger").trim()
      };

      let rows = Array.isArray(queryData)
        ? queryData
        : (queryData && Array.isArray(queryData.data) ? queryData.data : []);
      rows = [...rows].sort((left, right) => {
        if (left.Year != null && left.Month != null && right.Year != null && right.Month != null) {
          return (Number(left.Year) * 100 + Number(left.Month)) - (Number(right.Year) * 100 + Number(right.Month));
        }
        const leftKey = monthSortKey(left[xAxisField]);
        const rightKey = monthSortKey(right[xAxisField]);
        if (leftKey == null || rightKey == null) return 0;
        return leftKey - rightKey;
      });
      if (chartType === "bar" && options.orientation === "horizontal" && series[0]) {
        rows.sort((left, right) => Number(right[series[0].field] || 0) - Number(left[series[0].field] || 0));
        if (Number.isFinite(Number(options.displayLimit))) {
          rows = rows.slice(0, Number(options.displayLimit));
        }
      }
      const categories = rows.map(row => {
        if (row.Year != null && row.Month != null) {
          return normalizeMonthLabel(`${row.Year}-${row.Month}`);
        }
        return normalizeMonthLabel(row[xAxisField]);
      });

      const palette = [theme.primary, "#315872", "#5A7C94", "#7D9AAF", "#A2BAC9", "#C4D3DE"];
      const option = {
        animation: !window.matchMedia("(prefers-reduced-motion: reduce)").matches,
        animationDuration: 900,
        animationEasing: "cubicOut",
        title: { show: false },
        tooltip: {
          trigger: "item",
          backgroundColor: theme.surface,
          borderColor: theme.border,
          textStyle: { color: theme.primary }
        },
        legend: {
          top: 28,
          textStyle: { color: theme.secondaryText }
        },
        textStyle: { color: theme.secondaryText },
        color: palette
      };

      if (chartType === "pie" || chartType === "doughnut") {
        const firstSeries = series[0];
        option.tooltip.trigger = "item";
        option.legend = {
          bottom: 2,
          left: "center",
          textStyle: { color: theme.secondaryText }
        };
        option.series = [{
          type: "pie",
          center: ["50%", "43%"],
          radius: chartType === "doughnut"
            ? ["32%", "58%"]
            : ["46%", "68%"],
          roseType: chartType === "pie" ? false : undefined,
          itemStyle: { borderRadius: 8, borderColor: theme.surface, borderWidth: 3 },
          emphasis: { scale: true, scaleSize: 8, itemStyle: { shadowBlur: 18, shadowColor: theme.primaryTint } },
          label: { color: theme.secondaryText },
          data: rows.map(row => ({
            name: String(row[xAxisField] ?? ""),
            value: Number(row[firstSeries.field]) || 0
          }))
        }];
      } else {
        option.tooltip.trigger = "axis";
        option.tooltip.formatter = params => {
          const items = Array.isArray(params) ? params : [params];
          const label = items[0] && items[0].axisValueLabel
            ? items[0].axisValueLabel
            : items[0] && items[0].name;
          const lines = items.map(item => {
            const seriesItem = series.find(candidate => (candidate.name || candidate.field) === item.seriesName);
            const format = seriesItem && seriesItem.format;
            let value = Number(item.value);
            if (!Number.isFinite(value)) value = item.value;
            let display = String(value);
            if (typeof value === "number" && format === "currency") {
              display = `₹${value.toLocaleString("en-IN")}`;
            } else if (typeof value === "number" && format === "percentage") {
              display = `${value.toLocaleString("en-IN")}%`;
            } else if (typeof value === "number" && format === "number") {
              display = value.toLocaleString("en-IN");
            }
            return `${item.marker} ${item.seriesName}: ${display}`;
          });
          return [label, ...lines].filter(Boolean).join("<br>");
        };
        const horizontal = chartType === "bar" && options.orientation === "horizontal";
        if (horizontal) {
          option.grid = { left: "4%", right: "5%", top: "8%", bottom: "8%", containLabel: true };
          option.xAxis = {
            type: "value",
            splitLine: { lineStyle: { color: theme.primaryTint } },
            axisLabel: { color: theme.secondaryText, formatter: value => Number(value).toLocaleString("en-IN") }
          };
          option.yAxis = {
            type: "category",
            inverse: true,
            data: categories,
            axisLine: { show: false },
            axisTick: { show: false },
            axisLabel: {
              color: theme.secondaryText,
              width: 150,
              overflow: "truncate",
              ellipsis: "...",
              interval: 0
            }
          };
        } else {
          option.grid = { left: "5%", right: "4%", top: "12%", bottom: "12%", containLabel: true };
          option.xAxis = {
            type: "category",
            data: categories,
            axisLine: { lineStyle: { color: theme.border } },
            axisTick: { show: false },
            axisLabel: {
              color: theme.secondaryText,
              interval: 0,
              rotate: chartType === "bar" && categories.length > 6 ? 35 : 0,
              overflow: "truncate",
              ellipsis: "...",
              width: 70
            }
          };
          option.yAxis = {
            type: "value",
            splitLine: { lineStyle: { color: theme.primaryTint } },
            axisLabel: { color: theme.secondaryText, formatter: value => Number(value).toLocaleString("en-IN") }
          };
        }
        option.legend.show = series.length > 1;
        option.legend.top = 4;
        option.series = series.map((item, seriesIndex) => ({
          name: item.name || item.field,
          type: chartType === "line" ? "line" : "bar",
          smooth: chartType === "line",
          symbolSize: 7,
          itemStyle: {
            borderRadius: horizontal ? [0, 5, 5, 0] : [5, 5, 0, 0],
            color: palette[seriesIndex % palette.length]
          },
          lineStyle: { width: 3, color: palette[seriesIndex % palette.length] },
          areaStyle: chartType === "line"
            ? new window.echarts.graphic.LinearGradient(0, 0, 0, 1, [
                { offset: 0, color: `${palette[seriesIndex % palette.length]}55` },
                { offset: 1, color: `${palette[seriesIndex % palette.length]}05` }
              ])
            : undefined,
          emphasis: { focus: "series", itemStyle: { shadowBlur: 10, shadowColor: theme.primaryTint } },
          data: rows.map(row => Number(row[item.field]) || 0)
        }));
        if (rows.length > 10) {
          option.dataZoom = [
            { type: "inside", start: 0, end: 70 },
            { type: "slider", height: 16, bottom: 4, borderColor: theme.border, backgroundColor: theme.surfaceSoft, textStyle: { color: theme.secondaryText } }
          ];
        }
      }

      instance.setOption(option);
      instance.on("click", params => {
        const value = chartType === "pie" || chartType === "doughnut"
          ? params.name
          : categories[params.dataIndex];
        if (typeof onSelect === "function") onSelect(value);
      });
    },

    resize() {
      instances.forEach(instance => instance.resize());
    }
  };

  window.addEventListener("resize", () => window.DashboardCharts.resize());
})();
