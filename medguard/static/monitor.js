const monitor = document.getElementById("patient-monitor");

if (monitor) {
  const element = (id) => document.getElementById(id);
  const feedback = element("monitor-feedback");
  const interval = element("monitor-interval");
  const metric = element("monitor-metric");
  const commands = [...monitor.querySelectorAll("[data-command]")];
  const clock = new Intl.DateTimeFormat("en-GB", {
    timeZone: "UTC", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
  const format = (stamp) => clock.format(new Date(stamp * 1000));
  let state = JSON.parse(monitor.dataset.state);
  let chart;
  let pending = false;
  let connectionLost = false;
  let retryCommand;

  function drawHistory() {
    const plot = element("monitor-history");
    const historyData = element("monitor-history-data");
    plot.hidden = !state.history.length || typeof Chart === "undefined";
    historyData.hidden = !state.history.length;
    element("monitor-no-history").hidden = Boolean(state.history.length);
    const points = state.history.map(([stamp, values]) => [format(stamp), values[metric.value]]);
    const unit = metric.selectedOptions[0].dataset.unit;
    historyData.querySelector("ol").replaceChildren(...points.map(([stamp, value]) => {
      const item = document.createElement("li");
      item.textContent = `${stamp} · ${value} ${unit}`;
      return item;
    }));
    if (plot.hidden) {
      chart?.destroy();
      chart = undefined;
      return;
    }
    const data = {
      labels: points.map(([stamp]) => stamp),
      datasets: [{ data: points.map(([, value]) => value), borderColor: "#0f766e", pointRadius: 2 }],
    };
    if (chart) {
      chart.data = data;
      chart.options.scales.y.title.text = unit;
      chart.update("none");
    } else {
      chart = new Chart(plot.querySelector("canvas"), {
        type: "line", data, options: {
          animation: false, maintainAspectRatio: false, plugins: { legend: { display: false } },
          scales: { x: { ticks: { maxTicksLimit: 5 } }, y: { title: { display: true, text: unit } } },
        },
      });
    }
  }

  function render() {
    element("monitor-state").textContent = state.state === "completed"
      ? "Dataset playback completed" : state.state[0].toUpperCase() + state.state.slice(1);
    if (state.replay && element("dataset-progress")) {
      element("dataset-progress").value = state.replay.progress;
      element("dataset-position").textContent =
        `Source row ${state.replay.row ?? "—"} · Offset ${state.replay.offset ?? "—"} s · ${state.replay.remaining} remaining · ${state.replay.speed}×`;
    }
    element("transmission-state").textContent = state.transmission;
    const rejection = element("monitor-rejection");
    rejection.hidden = !state.rejection;
    if (state.rejection) {
      const age = Math.max(0, Math.floor(Date.now() / 1000) - state.verified_at);
      const lastVerified = state.verified_at === null ? "No verified observation available"
        : `Last verified ${age < 60 ? `${age} seconds` : `${Math.floor(age / 60)} minutes`} ago`;
      rejection.textContent = `${state.rejection} · ${lastVerified}`;
    }
    element("monitor-viewers").textContent = connectionLost ? "Unavailable" : state.viewers.join(", ") || "None";
    element("monitor-controller").textContent = connectionLost ? "Unavailable" : state.controller || "None";
    element("monitor-mode").textContent = !connectionLost && state.owns_control ? "Controlling" : "Viewing";
    for (const cell of monitor.querySelectorAll("[data-generated], [data-verified]")) {
      const type = cell.dataset.generated ? "generated" : "verified";
      cell.textContent = state[type][cell.dataset[type]] ?? "—";
    }
    for (const type of ["generated", "verified"]) {
      element(`${type}-at`).textContent = state[`${type}_at`] ? format(state[`${type}_at`]) : "";
    }
    for (const button of commands) {
      const action = button.dataset.command;
      const allowed = action === "acquire" ? !state.owns_control
        : action === "revoke" ? Boolean(state.controller)
        : state.owns_control && (!state.research_only || state.replay)
          && !(action === "start" && ["running", "completed"].includes(state.state))
          && !(action === "pause" && state.state !== "running");
      button.disabled = pending || connectionLost || !allowed;
    }
    if (interval) {
      interval.disabled = !state.owns_control || connectionLost;
      if (document.activeElement !== interval && !interval.dataset.dirty) interval.value = state.interval;
    }
    element("monitor-actions").replaceChildren(...state.actions.map(([action, user, stamp]) => {
      const item = document.createElement("li");
      item.textContent = `${format(stamp)} · ${user} · ${action}`;
      return item;
    }));
    drawHistory();
  }

  async function post(action) {
    if (pending || (!action && document.hidden)) return;
    pending = true;
    const fields = new URLSearchParams({
      csrf: monitor.dataset.token, tab: monitor.dataset.tab, keep_control: state.owns_control ? "1" : "0",
    });
    if (action) {
      fields.set("action", action);
      if (action === "interval") fields.set("interval", interval.value);
      if (["reset", "revoke"].includes(action)) fields.set("confirm", "yes");
      if (action === "revoke") fields.set("justification", element("monitor-justification").value);
      const fingerprint = JSON.stringify([action, fields.get("interval"), fields.get("justification")]);
      if (retryCommand?.fingerprint !== fingerprint) {
        retryCommand = { fingerprint, id: crypto.randomUUID() };
      }
      fields.set("command_id", retryCommand.id);
      render();
    }
    try {
      const response = await fetch(action ? monitor.dataset.control : monitor.dataset.heartbeat, {
        method: "POST", body: fields, signal: AbortSignal.timeout(8000),
      });
      if (response.redirected || response.status === 401) throw new Error("Sign in again to reconnect.");
      if (action && response.status < 500) retryCommand = undefined;
      if (response.status === 409 || response.status === 400) {
        const problem = response.headers.get("content-type")?.includes("application/json")
          ? await response.json() : { error: "Monitor command was rejected. Check the requested action." };
        feedback.textContent = problem.error;
        if (response.status === 409) state.owns_control = false;
      } else if (!response.ok) {
        throw new Error("Monitor request failed. Check the session and retry.");
      } else {
        state = await response.json();
        connectionLost = false;
        if (action === "interval") delete interval.dataset.dirty;
        if (action) feedback.textContent = state.duplicate ? "Repeat request ignored." : "";
      }
    } catch (error) {
      connectionLost = true;
      feedback.textContent = error.message;
    } finally {
      pending = false;
      render();
    }
  }

  for (const button of commands) {
    button.addEventListener("click", () => {
      const action = button.dataset.command;
      if (action === "revoke" && element("monitor-justification").value.trim().length < 12) {
        feedback.textContent = "Enter a justification of at least 12 characters.";
        element("monitor-justification").focus();
        return;
      }
      if (["reset", "revoke"].includes(action) && !window.confirm(`${button.textContent}?`)) return;
      if (action === "interval" && !interval.reportValidity()) return;
      post(action);
    });
  }
  interval?.addEventListener("input", () => { interval.dataset.dirty = "1"; });
  metric.addEventListener("change", drawHistory);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      element("monitor-viewers").textContent = "Refreshing";
      element("monitor-controller").textContent = "Refreshing";
      post();
    }
  });
  render();
  post();
  setInterval(post, 10000);
}
