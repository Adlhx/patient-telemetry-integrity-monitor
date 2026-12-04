const networkContent = document.getElementById("network-content");
let refreshing = false;

async function updateNetwork() {
  if (refreshing || document.hidden || networkContent.contains(document.activeElement)) return;
  refreshing = true;
  try {
    const response = await fetch(location.href, { signal: AbortSignal.timeout(4500) });
    if (!response.ok || response.redirected) return;
    const incoming = new DOMParser().parseFromString(await response.text(), "text/html")
      .getElementById("network-content");
    if (!incoming || networkContent.contains(document.activeElement)) return;
    const offset = networkContent.querySelector(".network-scroll").scrollLeft;
    if (incoming.innerHTML !== networkContent.innerHTML) {
      networkContent.replaceChildren(...incoming.childNodes);
      networkContent.querySelector(".network-scroll").scrollLeft = offset;
    }
  } catch {
    // The last recorded evidence remains visible if a refresh fails.
  } finally {
    refreshing = false;
  }
}

setInterval(updateNetwork, 4000);
