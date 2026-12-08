const menu = document.getElementById("menu");

if (menu) {
  const sidebar = document.getElementById("sidebar");
  const mobile = matchMedia("(max-width: 760px)");
  const research = document.querySelector(".research");

  document.documentElement.classList.add("js");

  function setNavigation(open) {
    document.body.classList.toggle("sidebar-closed", !open);
    document.body.classList.toggle("sidebar-open", open);
    menu.setAttribute("aria-expanded", String(open));
    sidebar.style.top = `${research.getBoundingClientRect().bottom}px`;
  }

  function resetNavigation() {
    setNavigation(!mobile.matches);
  }

  resetNavigation();
  mobile.addEventListener("change", resetNavigation);
  new ResizeObserver(() => {
    sidebar.style.top = `${research.getBoundingClientRect().bottom}px`;
  }).observe(research);
  menu.addEventListener("click", () => setNavigation(menu.getAttribute("aria-expanded") !== "true"));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && mobile.matches && menu.getAttribute("aria-expanded") === "true") {
      setNavigation(false);
      menu.focus();
    }
  });
}

const readings = document.querySelectorAll("[data-observed-at]");

if (readings.length) {
  function updateReadingAges() {
    const now = Math.floor(Date.now() / 1000);
    for (const reading of readings) {
      const seconds = Math.max(0, now - Number(reading.dataset.observedAt));
      if (seconds < 60) {
        reading.textContent = `${seconds}s ago`;
      } else if (seconds < 3600) {
        reading.textContent = `${Math.floor(seconds / 60)}m ago`;
      } else if (seconds < 86400) {
        reading.textContent = `${Math.floor(seconds / 3600)}h ago`;
      } else {
        reading.textContent = `${Math.floor(seconds / 86400)}d ago`;
      }
    }
  }

  setInterval(updateReadingAges, 1000);
}

if (typeof Chart !== "undefined") {
  for (const canvas of document.querySelectorAll("[data-chart]")) {
    const points = JSON.parse(canvas.dataset.points);
    const kind = canvas.dataset.chart;
    const history = kind === "heart-rate" || kind === "security-incidents";
    const unit = {
      "heart-rate": "Beats per minute", "verification-ms": "Milliseconds",
      "security-incidents": "Security events", "experiment-rates": "Percent",
    }[kind] ?? "Transmissions";
    new Chart(canvas, {
      type: history ? "line" : "bar",
      data: {
        labels: points.map(([label]) => label),
        datasets: [{
          data: points.map(([, value]) => value),
          label: unit,
          borderColor: "#0f766e",
          backgroundColor: history ? "#0f766e" : ["#0f766e", "#b91c1c"],
          maxBarThickness: 64,
        }],
      },
      options: {
        animation: false,
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          y: {
            beginAtZero: kind !== "heart-rate",
            max: kind === "experiment-rates" ? 100 : undefined,
            ticks: kind === "verification-ms" ? {} : { precision: 0 },
            title: { display: true, text: unit },
          },
          x: { ticks: { maxTicksLimit: 6 } },
        },
      },
    });
  }
}

const experimentForm = document.querySelector("[data-experiment-form]");
if (experimentForm) {
  const runButton = experimentForm.querySelector("button");
  const runStatus = experimentForm.querySelector("[data-experiment-status]");
  experimentForm.addEventListener("submit", () => {
    runButton.disabled = true;
    runStatus.textContent = "Running local deliveries…";
  });
  addEventListener("pageshow", () => {
    if (experimentForm.querySelector('select[name="device"]').options.length) runButton.disabled = false;
    runStatus.textContent = "";
  });
}

const datasetForm = document.querySelector("[data-dataset-upload]");
if (datasetForm) {
  datasetForm.addEventListener("submit", () => {
    datasetForm.querySelector("button").disabled = true;
    datasetForm.querySelector("[data-upload-status]").hidden = false;
  });
}
