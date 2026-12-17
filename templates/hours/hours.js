// The tooltip is the table of flyovers, filtered to the hovered stat, hour, breakdown value or
// map dot, and placed beside it. All but the dots can also be focused. On touch screens a tap
// shows it, until another tap outside it. Without JavaScript, and in print, the table is part of
// the page.
(() => {
  "use strict";

  const GAP = 8; // between the tooltip and what it is for
  const EDGE = 8; // between the tooltip and the edge of the window
  const CHART_LABELS = 26; // the totals above the plot and the hours below it
  const SCROLL_KEYS = { ArrowDown: 40, ArrowUp: -40, PageDown: 200, PageUp: -200 };

  // Safari sends pointermove when the page scrolls under a still pointer, so compare positions.
  let position = "";
  let hasMoved = false;
  document.addEventListener("pointermove", (event) => {
    const next = `${event.clientX},${event.clientY}`;
    hasMoved = next !== position;
    position = next;
  }, { capture: true });

  // Each view has its own tooltip, chart and breakdowns.
  document.querySelectorAll(".hours-card").forEach((card, index) => {
    const view = card.closest(".view");
    const chart = card.querySelector(".columns");
    const tooltip = card.querySelector(".flyover-tooltip");
    const scroller = tooltip.querySelector(".table-scroll");
    const status = tooltip.querySelector(".table-status");
    tooltip.id = `flyover-tooltip-${index}`;

    const groups = [...scroller.querySelectorAll("tbody")].map((body) => ({
      body,
      rule: body.querySelector(".rule-cell"), // none in an hour's heading
      rows: body.classList.contains("hour-heading") ? [] : [...body.rows].map((row) => {
        const cells = [...row.querySelectorAll("[data-label]")];
        const values = new Map(cells.map((cell) => [cell.dataset.label, cell.textContent]));
        return { row, number: row.dataset.pass, hour: body.dataset.hour, values };
      }),
    }));

    const filters = new Map(); // what each hoverable element shows
    let shown = null;
    let shownBy = ""; // hover, focus, tap or map

    // Returns how many rows show.
    function filterRows(filter) {
      let count = 0;
      for (const { body, rule, rows } of groups) {
        const visible = [];
        for (const item of rows) {
          item.row.hidden = Boolean(filter) && !filter.matches(item);
          if (!item.row.hidden) visible.push(item.row);
        }
        // An hour's heading has no rows of its own, and is only for the full table.
        body.hidden = Boolean(filter) && visible.length === 0;
        if (rule && visible.length) {
          // The cluster line spans the group's rows that show, so it moves to the first of them.
          if (rule.parentElement !== visible[0]) visible[0].prepend(rule);
          rule.rowSpan = visible.length;
        }
        count += visible.length;
      }
      return count;
    }

    // Below what it is for if it fits, else above, else on the side with more room.
    function place() {
      if (!shown) return;
      let { top, bottom, left, right } = shown.getBoundingClientRect();
      const section = shown.closest(".summary");
      // Clear of all the stats, so that it stays level while sweeping across them.
      if (section) ({ top, bottom } = section.getBoundingClientRect());
      const row = shown.closest("tr");
      // Clear of the whole row, so that it covers none of the small values listed in it.
      if (row) ({ top, bottom } = row.getBoundingClientRect());
      if (chart.contains(shown)) {
        // Clear of the whole chart, so that it covers no bars and stays level while sweeping.
        const plot = chart.getBoundingClientRect();
        top = plot.top - CHART_LABELS;
        bottom = plot.bottom + CHART_LABELS;
      }
      const { clientWidth, clientHeight } = document.documentElement;
      tooltip.style.visibility = bottom < 0 || top > clientHeight ? "hidden" : "";

      const scrolled = scroller.scrollTop;
      tooltip.style.maxHeight = "none"; // to measure all of it
      const { width, height } = tooltip.getBoundingClientRect();
      const roomBelow = clientHeight - bottom - GAP - EDGE;
      const roomAbove = top - GAP - EDGE;
      const below = height <= roomBelow || (height > roomAbove && roomBelow >= roomAbove);
      const used = Math.min(height, Math.max(120, below ? roomBelow : roomAbove));
      const x = (left + right - width) / 2;
      const y = below ? bottom + GAP : top - GAP - used;

      tooltip.style.maxHeight = `${used}px`;
      tooltip.style.left = `${Math.max(EDGE, Math.min(clientWidth - width - EDGE, x))}px`;
      tooltip.style.top = `${Math.max(EDGE, Math.min(clientHeight - used - EDGE, y))}px`;
      scroller.scrollTop = scrolled; // measuring loses it
    }

    function show(element, by = "") {
      if (element === shown) return;
      shown?.classList.remove("is-selected");
      shown?.removeAttribute("aria-describedby");
      shown = element;
      shownBy = by;

      const filter = element && filters.get(element);
      tooltip.classList.toggle("is-open", Boolean(filter));
      tooltip.classList.toggle("is-touch", by === "tap");
      const count = filterRows(filter); // all of them when closed, for printing
      status.textContent = filter ? filter.summary : "";
      if (!filter) return;

      tooltip.classList.toggle("has-no-rows", count === 0);
      element.classList.add("is-selected");
      element.setAttribute("aria-describedby", tooltip.id);
      scroller.scrollTop = 0;
      place();
    }

    function watch(element, filter) {
      filters.set(element, filter);
      // Only the innermost counts, as small values are inside their row.
      const isTarget = (event) => event.target.closest("[tabindex]") === element;
      element.addEventListener("pointermove", (event) => {
        if (hasMoved && event.pointerType !== "touch" && isTarget(event)) show(element, "hover");
      });
      // A touch that turns into scrolling is canceled, so it never gets here.
      element.addEventListener("pointerup", (event) => {
        if (event.pointerType === "touch" && isTarget(event)) {
          show(shown === element ? null : element, "tap");
        }
      });
      // Only for the keyboard: clicks and taps focus an element too.
      element.addEventListener("focus", () => {
        if (element.matches(":focus-visible")) show(element, "focus");
      });
      element.addEventListener("blur", () => {
        if (shown === element && shownBy === "focus") show(null);
      });
    }

    // Listens on the whole chart or list, so that nothing flashes between neighbors.
    function watchArea(area) {
      area.addEventListener("pointerleave", (event) => {
        if (event.pointerType !== "touch") show(null); // a finger leaves after every tap
      });
      // The pointer can't go into the tooltip, so the wheel scrolls the rows that don't fit, and
      // then the page as usual.
      area.addEventListener("wheel", (event) => {
        if (!shown || event.ctrlKey) return;
        const before = scroller.scrollTop;
        scroller.scrollTop += event.deltaY * (event.deltaMode ? 16 : 1); // lines or pixels
        if (scroller.scrollTop !== before) event.preventDefault();
      }, { passive: false });
    }

    for (const column of chart.querySelectorAll(".column")) {
      const { hour, summary } = column.dataset;
      watch(column, { summary, matches: (item) => item.hour === hour });
    }
    watchArea(chart);

    // A view's stats are above the map, apart from the rest of it.
    const viewClass = view.classList.contains("airline-view") ? "airline-view" : "all-view";
    for (const stat of document.querySelectorAll(`.${viewClass} .summary [data-numbers]`)) {
      const counted = new Set(stat.dataset.numbers.split(" "));
      watch(stat, { summary: stat.dataset.summary, matches: (item) => counted.has(item.number) });
      watchArea(stat);
    }

    for (const breakdown of view.querySelectorAll(".breakdown-card")) {
      const { field } = breakdown.dataset;
      const list = breakdown.querySelector("tbody");
      for (const row of list.rows) {
        const { value, summary } = row.querySelector("[data-value]").dataset;
        row.tabIndex = 0;
        const matches = (item) => item.values.get(field) === value;
        watch(row, { summary, matches });

        for (const element of row.querySelectorAll(".nested-value")) {
          const { field: nestedField, nested, summary: nestedSummary } = element.dataset;
          watch(element, {
            summary: nestedSummary,
            matches: (item) => matches(item) && item.values.get(nestedField) === nested,
          });
        }
      }
      watchArea(list);
    }

    // Both views share the map, which says which dot to show.
    const dots = new Map();
    const numbers = new Set(groups.flatMap(({ rows }) => rows.map((item) => item.number)));
    for (const dot of document.querySelectorAll(".map-point")) {
      const number = dot.dataset.pass;
      if (!numbers.has(number)) continue; // not in this view
      dots.set(number, dot);
      filters.set(dot, {
        summary: dot.querySelector("title").textContent,
        matches: (item) => item.number === number,
      });
    }
    document.addEventListener("map-filter", (event) => {
      show(dots.get(event.detail) ?? null, "map");
    });

    document.addEventListener("pointerup", (event) => {
      if (event.pointerType !== "touch" || tooltip.contains(event.target)) return;
      if (event.target.closest(".map-stage")) return; // map.js handles these taps
      // A tap on something that filters has already been handled.
      for (const element of filters.keys()) {
        if (element.contains(event.target)) return;
      }
      show(null);
    });

    document.addEventListener("keydown", (event) => {
      if (!shown) return;
      if (event.key === "Escape") show(null);
      else if (shown === document.activeElement && SCROLL_KEYS[event.key]) {
        const before = scroller.scrollTop;
        scroller.scrollTop += SCROLL_KEYS[event.key];
        if (scroller.scrollTop !== before) event.preventDefault();
      }
    });

    // Scrolling moves what is hovered from under the pointer. Otherwise the tooltip follows it.
    window.addEventListener("scroll", () => {
      if (shownBy === "hover") show(null);
      else place();
    }, { passive: true });
    window.addEventListener("resize", place);
    window.addEventListener("beforeprint", () => show(null));
    document.querySelector(".view-toggle")?.addEventListener("change", () => show(null));
  });
})();
