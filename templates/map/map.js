// Pan and zoom the map. A hovered or tapped dot gets a ring and opens the tooltip in hours.js. Without JavaScript the map still shows, with hover titles.
(() => {
  "use strict";

  const svg = document.querySelector(".map");
  if (!svg) return;

  const MAX_ZOOM = 8;
  const DOT_RADIUS = 5; // screen pixels, at any zoom
  const SELECTION_RADIUS = 10;
  const TAP_RADIUS = 16; // for fingers
  const HOVER_RADIUS = 8; // for the mouse, a little beyond the dot
  const DRAG_THRESHOLD = 4;

  const width = Number(svg.dataset.width);
  const height = Number(svg.dataset.height);
  const card = svg.closest(".map-card");
  const points = [...svg.querySelectorAll(".map-point")];
  const selection = svg.querySelector(".map-selection");
  const controls = card.querySelector(".map-controls");
  const viewToggle = document.querySelector(".view-toggle");
  const pointers = new Map();

  let zoom = 1;
  let center = { x: width / 2, y: height / 2 };
  let box = null; // screen position and size of the map
  let unit = 1; // map pixels per screen pixel
  let moved = false;
  let start = null;
  let tapped = ""; // the dot tapped on a touch screen
  let hovered = ""; // the dot under the mouse
  let mouse = ""; // where the mouse last was

  const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

  function draw() {
    box = svg.getBoundingClientRect();
    if (!box.width || !box.height) return;

    const fit = Math.max(width / box.width, height / box.height);
    unit = fit / zoom;
    const slackX = (box.width * (fit - unit)) / 2;
    const slackY = (box.height * (fit - unit)) / 2;
    center = {
      x: clamp(center.x, width / 2 - slackX, width / 2 + slackX),
      y: clamp(center.y, height / 2 - slackY, height / 2 + slackY),
    };
    const left = center.x - (box.width * unit) / 2;
    const top = center.y - (box.height * unit) / 2;
    svg.setAttribute("viewBox", `${left} ${top} ${box.width * unit} ${box.height * unit}`);

    for (const point of points) point.setAttribute("r", DOT_RADIUS * unit);
    selection.setAttribute("r", SELECTION_RADIUS * unit);
    svg.classList.toggle("is-zoomed", zoom > 1);
    controls.querySelector('[data-zoom="in"]').disabled = zoom === MAX_ZOOM;
    controls.querySelector('[data-zoom="out"]').disabled = zoom === 1;
  }

  // Zoom, keeping the map position under the given screen position in place.
  function zoomBy(factor, clientX, clientY) {
    dismiss(); // the dots move
    box = svg.getBoundingClientRect();
    const dx = (clientX ?? box.left + box.width / 2) - box.left - box.width / 2;
    const dy = (clientY ?? box.top + box.height / 2) - box.top - box.height / 2;
    const next = clamp(zoom * factor, 1, MAX_ZOOM);
    const change = unit - (unit * zoom) / next;
    center = { x: center.x + dx * change, y: center.y + dy * change };
    zoom = next;
    draw();
  }

  function panBy(dx, dy) {
    dismiss();
    center = { x: center.x - dx * unit, y: center.y - dy * unit };
    draw();
  }

  function isShown(point) {
    return point.classList.contains("is-airline") || Boolean(viewToggle?.checked);
  }

  function drawRing() {
    const number = hovered || tapped;
    const point = points.find((item) => item.dataset.pass === number);
    selection.setAttribute("visibility", point ? "visible" : "hidden");
    if (point) {
      selection.setAttribute("cx", point.getAttribute("cx"));
      selection.setAttribute("cy", point.getAttribute("cy"));
    }
  }

  // hours.js shows this flyover in the tooltip, or closes it for "".
  function filterTable(number) {
    document.dispatchEvent(new CustomEvent("map-filter", { detail: number }));
  }

  function hover(number) {
    if (number === hovered) return;
    hovered = number;
    svg.classList.toggle("is-over-dot", number !== ""); // the cursor, for dots within reach
    drawRing();
    filterTable(number);
  }

  function setTapped(number) {
    tapped = number;
    drawRing();
  }

  function dismiss() {
    hover("");
    if (!tapped) return;
    setTapped("");
    filterTable("");
  }

  function findNearest(clientX, clientY, radius) {
    box = svg.getBoundingClientRect();
    const x = center.x + (clientX - box.left - box.width / 2) * unit;
    const y = center.y + (clientY - box.top - box.height / 2) * unit;
    let nearest = "";
    let best = radius * unit;
    for (const point of points.filter(isShown)) {
      const distance = Math.hypot(point.cx.baseVal.value - x, point.cy.baseVal.value - y);
      if (distance <= best) {
        best = distance;
        nearest = point.dataset.pass;
      }
    }
    return nearest;
  }

  function applyFilter() {
    hover("");
    const point = points.find((item) => item.dataset.pass === tapped);
    if (point && !isShown(point)) setTapped("");
  }

  svg.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    svg.setPointerCapture(event.pointerId);
    start = { x: event.clientX, y: event.clientY };
    moved = pointers.size > 1;
  });

  svg.addEventListener("pointermove", (event) => {
    const last = pointers.get(event.pointerId);
    if (!last) {
      if (event.pointerType === "touch") return;
      // Safari also sends this when the page scrolls under a still mouse.
      const at = `${event.clientX},${event.clientY}`;
      if (at !== mouse) hover(findNearest(event.clientX, event.clientY, HOVER_RADIUS));
      mouse = at;
      return;
    }
    const next = { x: event.clientX, y: event.clientY };

    if (pointers.size === 2) {
      const other = [...pointers].find(([id]) => id !== event.pointerId)[1];
      const before = Math.hypot(last.x - other.x, last.y - other.y);
      const after = Math.hypot(next.x - other.x, next.y - other.y);
      if (before) zoomBy(after / before, (next.x + other.x) / 2, (next.y + other.y) / 2);
    } else if (moved || Math.hypot(next.x - start.x, next.y - start.y) > DRAG_THRESHOLD) {
      moved = true;
      svg.classList.add("is-dragging");
      panBy(next.x - last.x, next.y - last.y);
    }
    pointers.set(event.pointerId, next);
  });

  function release(event) {
    if (!pointers.delete(event.pointerId)) return;
    svg.classList.remove("is-dragging");
    if (event.type !== "pointerup" || moved || event.pointerType !== "touch") return;
    // With no hover on touch screens, a tap filters the table, and a second tap undoes it.
    const nearest = findNearest(event.clientX, event.clientY, TAP_RADIUS);
    setTapped(nearest === tapped ? "" : nearest);
    filterTable(tapped);
  }
  svg.addEventListener("pointerup", release);
  svg.addEventListener("pointercancel", release);
  svg.addEventListener("pointerleave", (event) => {
    if (event.pointerType !== "touch") hover("");
  });
  // The ring goes when hours.js closes the tooltip: on a tap outside it and the map.
  document.addEventListener("pointerup", (event) => {
    if (event.pointerType !== "touch") return;
    if (event.target.closest(".map-stage, .flyover-tooltip")) return;
    setTapped("");
  });
  // Scrolling the page moves the dot from under the mouse.
  window.addEventListener("scroll", () => hover(""), { passive: true });

  svg.addEventListener("dblclick", (event) => zoomBy(2, event.clientX, event.clientY));

  // A plain wheel scrolls the page. Ctrl or Cmd + wheel, or a trackpad pinch, zooms.
  svg.addEventListener("wheel", (event) => {
    if (!event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    zoomBy(Math.exp(-clamp(event.deltaY, -50, 50) / 100), event.clientX, event.clientY);
  }, { passive: false });

  svg.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const moves = { ArrowLeft: [60, 0], ArrowRight: [-60, 0], ArrowUp: [0, 60], ArrowDown: [0, -60] };
    if (event.key === "+" || event.key === "=") zoomBy(1.5);
    else if (event.key === "-") zoomBy(1 / 1.5);
    else if (moves[event.key] && zoom > 1) panBy(...moves[event.key]);
    else return;
    event.preventDefault();
  });

  controls.addEventListener("click", (event) => {
    const action = event.target.closest("button")?.dataset.zoom;
    if (action === "in") zoomBy(1.5);
    if (action === "out") zoomBy(1 / 1.5);
    if (action === "reset") zoomBy(1 / zoom);
  });

  viewToggle?.addEventListener("change", applyFilter);
  new ResizeObserver(draw).observe(svg);

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") dismiss();
  });
  // The tooltip replaces the browser's own, which hours.js has read by now.
  for (const point of points) point.querySelector("title")?.remove();
  controls.hidden = false;
  draw();
  applyFilter();
})();
