const activity = document.getElementById("transmission-events");
const liveStatus = document.getElementById("transmission-refresh");
const totals = document.querySelectorAll("#transmission-totals strong");
const nextPage = document.getElementById("transmission-next");
const endpoint = new URL(location.href);
endpoint.searchParams.set("feed", "1");
let refreshInProgress = false;

function eventRow(entry) {
  const row = document.createElement("tr");
  const heading = document.createElement("th");
  heading.scope = "row";
  const link = document.createElement("a");
  link.href = entry.href;
  link.textContent = `#${entry.id}`;
  heading.append(link);
  row.append(heading);
  for (const value of [entry.received, entry.protocol, entry.sender ?? "Unidentified",
    entry.source ?? "—", entry.destination ?? "—", entry.duration]) {
    row.insertCell().textContent = value;
  }
  const status = document.createElement("span");
  status.className = `status ${entry.verified ? "verified" : "rejected"}`;
  status.textContent = entry.status;
  row.insertCell().append(status);
  return row;
}

async function refreshTransmissions() {
  if (document.hidden || refreshInProgress) return;
  refreshInProgress = true;
  try {
    const response = await fetch(endpoint, { signal: AbortSignal.timeout(5000) });
    if (response.redirected || !response.ok) throw new Error("Activity unavailable");
    const { entries, totals: [received, verified], next } = await response.json();
    if (!activity.contains(document.activeElement)) {
      if (entries.length) {
        activity.replaceChildren(...entries.map(eventRow));
      } else {
        const row = document.createElement("tr");
        const cell = row.insertCell();
        cell.colSpan = 8;
        cell.className = "empty";
        cell.textContent = "No matching transmissions.";
        activity.replaceChildren(row);
      }
    }
    const counts = [received, verified, received - verified];
    totals.forEach((element, index) => { element.textContent = counts[index]; });
    const canvas = document.querySelector('[data-chart="outcomes"]');
    if (canvas && typeof Chart !== "undefined") {
      const chart = Chart.getChart(canvas);
      if (chart) {
        chart.data.datasets[0].data = counts.slice(1);
        chart.update("none");
        canvas.setAttribute("aria-label", `${verified} verified and ${received - verified} rejected`);
      }
    }
    nextPage.hidden = !next;
    if (next) nextPage.href = next;
    if (liveStatus.textContent !== "Live updates") liveStatus.textContent = "Live updates";
    liveStatus.className = "status verified";
  } catch {
    liveStatus.textContent = "Updates unavailable";
    liveStatus.className = "status pending";
  } finally {
    refreshInProgress = false;
  }
}

refreshTransmissions();
setInterval(refreshTransmissions, 3000);
