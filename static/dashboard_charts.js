(function () {
  const instances = [];
  const observers = [];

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

  function formatAxisTick(value) {
    const num = Number(value);
    if (!Number.isFinite(num)) return String(value ?? "");
    const abs = Math.abs(num);
    if (abs >= 10000000) return `${(num / 10000000).toFixed(1).replace(/\.0$/, "")} Cr`;
    if (abs >= 100000) return `${(num / 100000).toFixed(1).replace(/\.0$/, "")} L`;
    return num.toLocaleString("en-IN");
  }

  window.DashboardCharts = {
    disposeAll() {
      observers.forEach(observer => observer.disconnect());
      observers.length = 0;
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
      if (typeof ResizeObserver === "function") {
        const observer = new ResizeObserver(() => {
          if (!instance.isDisposed()) instance.resize();
        });
        observer.observe(container);
        observers.push(observer);
      }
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

      const palette = ["#10B981", "#F59E0B", "#E4E4E7", "#34D399", "#FBBF24"];
      const gridColor = "rgba(255, 255, 255, 0.08)";
      const axisColor = "rgba(255, 255, 255, 0.22)";
      const labelColor = theme.secondaryText || "#A1A1AA";
      const option = {
        animation: !window.matchMedia("(prefers-reduced-motion: reduce)").matches,
        animationDuration: 900,
        animationEasing: "cubicOut",
        title: { show: false },
        tooltip: {
          trigger: "item",
          backgroundColor: "#141419",
          borderColor: "rgba(16, 185, 129, 0.35)",
          textStyle: { color: "#FAFAFA" }
        },
        legend: {
          top: 4,
          textStyle: { color: labelColor, fontSize: 12 }
        },
        textStyle: { color: labelColor },
        color: palette
      };

      if (chartType === "pie" || chartType === "doughnut") {
        const firstSeries = series[0];
        option.tooltip.trigger = "item";
        option.legend = {
          bottom: 2,
          left: "center",
          textStyle: { color: labelColor }
        };
        option.series = [{
          type: "pie",
          center: ["50%", "43%"],
          radius: chartType === "doughnut"
            ? ["32%", "58%"]
            : ["46%", "68%"],
          roseType: chartType === "pie" ? false : undefined,
          itemStyle: { borderRadius: 8, borderColor: "#141419", borderWidth: 3 },
          emphasis: { scale: true, scaleSize: 8, itemStyle: { shadowBlur: 18, shadowColor: "rgba(16, 185, 129, 0.35)" } },
          label: { color: labelColor },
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
            const seriesItem = series.find(candidate =>
              (candidate.label || candidate.name || candidate.field) === item.seriesName
            );
            const format = seriesItem && seriesItem.format;
            let value = Number(item.value);
            if (!Number.isFinite(value)) value = item.value;
            let display = String(value);
            if (typeof value === "number" && format === "currency") {
              display = `₹${value.toLocaleString("en-IN")}`;
            } else if (typeof value === "number" && format === "percentage") {
              display = `${value.toLocaleString("en-IN")}%`;
            } else if (typeof value === "number") {
              display = value.toLocaleString("en-IN");
            }
            return `${item.marker} ${item.seriesName}: ${display}`;
          });
          return [label, ...lines].filter(Boolean).join("<br>");
        };
        const horizontal = chartType === "bar" && options.orientation === "horizontal";
        const hasZoom = !horizontal && rows.length > 10;
        const rotateLabels = !horizontal && categories.length > 7;
        if (horizontal) {
          option.grid = { left: 10, right: 20, top: series.length > 1 ? 36 : 12, bottom: 12, containLabel: true };
          option.xAxis = {
            type: "value",
            splitNumber: 4,
            splitLine: { lineStyle: { color: gridColor } },
            axisLabel: {
              color: labelColor,
              fontSize: 11,
              hideOverlap: true,
              formatter: formatAxisTick
            }
          };
          option.yAxis = {
            type: "category",
            inverse: true,
            data: categories,
            axisLine: { show: false },
            axisTick: { show: false },
            axisLabel: {
              color: labelColor,
              fontSize: 11,
              width: 140,
              overflow: "truncate",
              ellipsis: "...",
              interval: 0
            }
          };
        } else {
          option.grid = {
            left: 12,
            right: 18,
            top: series.length > 1 ? 40 : 16,
            bottom: hasZoom ? 50 : (rotateLabels ? 24 : 14),
            containLabel: true
          };
          option.xAxis = {
            type: "category",
            data: categories,
            axisLine: { lineStyle: { color: axisColor } },
            axisTick: { show: false },
            axisLabel: {
              color: labelColor,
              fontSize: 11,
              interval: "auto",
              hideOverlap: true,
              rotate: rotateLabels ? 32 : 0,
              margin: 10,
              overflow: "truncate",
              ellipsis: "...",
              width: rotateLabels ? 84 : 96
            }
          };
          option.yAxis = {
            type: "value",
            splitNumber: 5,
            splitLine: { lineStyle: { color: gridColor } },
            axisLabel: { color: labelColor, fontSize: 11, formatter: formatAxisTick }
          };
        }
        option.legend.show = series.length > 1;
        option.legend.top = 2;
        option.legend.left = "center";
        option.series = series.map((item, seriesIndex) => ({
          name: item.label || item.name || item.field,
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
        if (hasZoom) {
          option.dataZoom = [
            { type: "inside", start: 0, end: 100 },
            {
              type: "slider",
              height: 18,
              bottom: 4,
              start: 0,
              end: 100,
              brushSelect: false,
              borderColor: "rgba(255, 255, 255, 0.14)",
              backgroundColor: "#101216",
              fillerColor: "rgba(16, 185, 129, 0.16)",
              handleStyle: { color: "#10B981", borderColor: "#6EE7B7" },
              moveHandleStyle: { color: "#10B981" },
              dataBackground: {
                lineStyle: { color: "#10B981", opacity: 0.45 },
                areaStyle: { color: "#10B981", opacity: 0.12 }
              },
              selectedDataBackground: {
                lineStyle: { color: "#F59E0B", opacity: 0.85 },
                areaStyle: { color: "#F59E0B", opacity: 0.18 }
              },
              textStyle: { color: labelColor, fontSize: 10 }
            }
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
      instances.forEach(instance => {
        if (!instance.isDisposed()) instance.resize();
      });
    }
  };

  window.addEventListener("resize", () => window.DashboardCharts.resize());
})();