// While an hour is hovered or focused, its table shows only that hour; otherwise every hour.
// On touch screens a tap shows the hour, until it is tapped again or a tap lands outside the card.
(() => {
  "use strict";

  // Safari sends pointermove when the page scrolls under a still pointer, so compare positions.
  let position = "";
  let hasMoved = false;
  document.addEventListener("pointermove", (event) => {
    const next = `${event.clientX},${event.clientY}`;
    hasMoved = next !== position;
    position = next;
  }, { capture: true });

  for (const card of document.querySelectorAll(".hours-card")) {
    const chart = card.querySelector(".columns");
    const scroller = card.querySelector(".table-scroll");
    const bodies = [...scroller.querySelectorAll("tbody")];
    const status = card.querySelector(".table-status");

    let shown = null;
    let allHoursScroll = 0; // where the full table was scrolled to

    function show(column) {
      if (column === shown) return;
      if (!shown) allHoursScroll = scroller.scrollTop;
      shown?.classList.remove("is-selected");
      column?.classList.add("is-selected");

      for (const body of bodies) {
        body.hidden = column !== null && body.dataset.hour !== column.dataset.hour;
      }
      scroller.classList.toggle("is-filtered", column !== null);
      scroller.scrollTop = column ? 0 : allHoursScroll;
      status.textContent = column ? column.dataset.summary : "";
      shown = column;
    }

    for (const column of chart.querySelectorAll(".column")) {
      column.addEventListener("pointermove", (event) => {
        if (hasMoved && event.pointerType !== "touch") show(column);
      });
      // A touch that turns into scrolling is canceled, so it never gets here.
      column.addEventListener("pointerup", (event) => {
        if (event.pointerType === "touch") show(shown === column ? null : column);
      });
      // Only for the keyboard: clicks and taps focus a column too.
      column.addEventListener("focus", () => {
        if (column.matches(":focus-visible")) show(column);
      });
      column.addEventListener("blur", () => {
        if (shown === column && !column.matches(":hover")) show(null);
      });
    }

    chart.addEventListener("pointerleave", (event) => {
      if (event.pointerType !== "touch") show(null); // a finger leaves after every tap
    });
    document.addEventListener("pointerup", (event) => {
      if (event.pointerType === "touch" && !card.contains(event.target)) show(null);
    });

    // The pointer can't go to the table without showing all hours, so over the chart the wheel
    // scrolls an hour that doesn't fit, and then the page as usual.
    chart.addEventListener("wheel", (event) => {
      if (!shown || event.ctrlKey) return;
      const before = scroller.scrollTop;
      scroller.scrollTop += event.deltaY * (event.deltaMode ? 16 : 1); // lines or pixels
      if (scroller.scrollTop !== before) event.preventDefault();
    }, { passive: false });
  }
})();
