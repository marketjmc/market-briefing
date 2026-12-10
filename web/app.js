"use strict";

document.querySelector("#refresh").addEventListener("click", () => {
  const url = new URL(location.href);
  url.searchParams.set("refresh", Date.now());
  url.hash = "";
  location.replace(url);
});

const freshness = document.querySelector("#freshness");
if (freshness) {
  function updateFreshness() {
    freshness.hidden = Date.now() - Date.parse(freshness.dataset.updated) < 18 * 3600000;
  }
  updateFreshness();
  window.addEventListener("pageshow", updateFreshness);
  window.setInterval(updateFreshness, 60000);
}

const selector = document.querySelector("#trend-index");
if (selector) {
  const history = JSON.parse(document.querySelector("#trend-data").textContent);
  const format = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 2 });

  function draw(days) {
    const canvas = document.querySelector("#trend" + days);
    const caption = document.querySelector("#trend" + days + "-label");
    const points = (history[selector.value] || []).slice(-days);
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    const scale = window.devicePixelRatio || 1;
    canvas.width = width * scale;
    canvas.height = height * scale;
    const ctx = canvas.getContext("2d");
    ctx.scale(scale, scale);
    if (points.length < 2) {
      caption.textContent = "추세 확인 불가";
      canvas.setAttribute("aria-label", caption.textContent);
      return;
    }
    const values = points.map(point => point[1]);
    const min = Math.min(...values);
    const max = Math.max(...values);
    const first = points[0];
    const last = points.at(-1);
    ctx.strokeStyle = "#d9e2ed";
    for (let line = 1; line <= 3; line++) {
      const y = height * line / 4;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
    }
    ctx.strokeStyle = last[1] >= first[1] ? "#b32637" : "#1754a2";
    ctx.lineWidth = 2;
    ctx.beginPath();
    values.forEach((value, index) => {
      const x = 5 + index / (values.length - 1) * (width - 10);
      const y = max === min ? height / 2 : 9 + (max - value) / (max - min) * (height - 18);
      if (index === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
    caption.textContent = first[0] + " ~ " + last[0] + " · " + points.length + "개 관측 · " +
      format.format(first[1]) + " → " + format.format(last[1]);
    canvas.setAttribute("aria-label", caption.textContent);
  }

  function redraw() {
    draw(5);
    draw(30);
  }
  selector.addEventListener("change", redraw);
  new ResizeObserver(redraw).observe(document.querySelector(".trend-grid"));
  redraw();
}
