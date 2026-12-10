// Connects this page to the Dictate app running on this PC: the same calls the page made
// in the earlier version (invoke / listen), over the app's local server. The token in the
// address proves the page was opened by Dictate.
(() => {
  const token = new URLSearchParams(location.search).get("t") || "";
  const handlers = {};
  const dispatch = (name, payload) => (handlers[name] || []).forEach((f) => { try { f({ payload }); } catch (e) { console.error(e); } });

  async function invoke(cmd, args) {
    const r = await fetch("/api/" + cmd, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Dictate-Token": token },
      body: JSON.stringify(args || {}),
    });
    if (!r.ok) throw "Dictate is not running";
    const out = await r.json();
    if (!out.ok) throw out.error;
    return out.value;
  }

  function banner(text) {
    let b = document.getElementById("bridge-banner");
    if (!b) {
      b = document.createElement("div");
      b.id = "bridge-banner";
      b.style.cssText = "position:fixed;left:0;right:0;top:0;padding:8px 14px;background:#b91c1c;color:#fff;font:13px 'Segoe UI',sans-serif;z-index:99";
      document.body.appendChild(b);
    }
    b.textContent = text;
    b.hidden = !text;
  }

  let es = null;
  function connect() {
    es = new EventSource("/events?t=" + encodeURIComponent(token));
    es.onopen = () => { banner(""); invoke("get_status").then((s) => dispatch("status", s)).catch(() => {}); };
    es.onmessage = (m) => {
      const { event, payload } = JSON.parse(m.data);
      if (event === "app-quit") { es.close(); banner("Dictate has quit. Close this window, or start Dictate again."); return; }
      dispatch(event, payload);
    };
    es.onerror = () => banner("Not connected to Dictate. Is it still running?");
  }

  window.__TAURI__ = {
    core: { invoke },
    event: { listen: async (name, fn) => { (handlers[name] ||= []).push(fn); return () => {}; } },
  };
  addEventListener("load", () => {
    connect();
    const tab = location.hash.slice(1);
    if (tab) dispatch("show-tab", tab);
  });
})();
