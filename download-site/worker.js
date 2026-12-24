// Dictate download page: a Cloudflare Worker named "dictate".
//
//   /                              the download page (always shows the newest release)
//   /download/Dictate-latest.zip   the newest GitHub release zip, streamed through this Worker
//   /version.json                  {"version": "0.5.2", "file": "..."}
//
// Nothing is uploaded to Cloudflare: each request asks GitHub which release is newest
// (cached for 10 minutes) and passes that release's zip through. Tagging a new release
// (git tag v0.4.7 && git push --tags) updates this page with no redeploy.
//
// Deploy: paste into the Cloudflare dashboard (Workers & Pages > dictate > Edit code), or
// `npx wrangler deploy download-site/worker.js --name dictate --compatibility-date 2025-09-01`.

const REPO = "Sandesh2810/dictate-app";
const FALLBACK_TAG = "v0.5.2";
const TAG_RE = /^v\d+\.\d+\.\d+$/;

async function latestTag(ctx) {
  const cache = caches.default;
  const key = new Request("https://dictate.internal/latest-tag");
  const hit = await cache.match(key);
  if (hit) return await hit.text();
  let tag = FALLBACK_TAG;
  try {
    // github.com/<repo>/releases/latest answers with a redirect to .../releases/tag/<tag>.
    // This avoids GitHub's API and its per-IP rate limit.
    const r = await fetch(`https://github.com/${REPO}/releases/latest`, {
      redirect: "manual",
      headers: { "User-Agent": "dictate-download-page" },
    });
    const loc = r.headers.get("Location") || "";
    const t = decodeURIComponent(loc.split("/releases/tag/")[1] || "");
    if (TAG_RE.test(t)) tag = t;
  } catch (_) { /* keep the fallback */ }
  ctx.waitUntil(cache.put(key, new Response(tag, { headers: { "Cache-Control": "max-age=600" } })));
  return tag;
}

function fileFor(tag) {
  return `Dictate-${tag.slice(1)}-windows.zip`;
}

async function download(ctx) {
  const tag = await latestTag(ctx);
  const name = fileFor(tag);
  const upstream = await fetch(`https://github.com/${REPO}/releases/download/${tag}/${name}`, {
    headers: { "User-Agent": "dictate-download-page" },
    cf: { cacheEverything: true, cacheTtl: 86400 },
  });
  if (!upstream.ok || !upstream.body) {
    return new Response("The download is not available right now. Please try again in a minute.", {
      status: 502, headers: { "Content-Type": "text/plain; charset=utf-8" },
    });
  }
  const h = new Headers();
  h.set("Content-Type", "application/zip");
  h.set("Content-Disposition", `attachment; filename="${name}"`);
  const len = upstream.headers.get("Content-Length");
  if (len) h.set("Content-Length", len);
  h.set("Cache-Control", "no-store");
  h.set("X-Content-Type-Options", "nosniff");
  return new Response(upstream.body, { status: 200, headers: h });
}

const LOGO = `<svg viewBox="0 0 100 100" aria-hidden="true"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#2A2A30"/><stop offset="1" stop-color="#0C0C0E"/></linearGradient></defs><rect x="2" y="2" width="96" height="96" rx="23" fill="#4A3A2E"/><rect x="4.5" y="4.5" width="91" height="91" rx="20.5" fill="url(#g)"/><g fill="#FFB072"><rect x="21.25" y="39" width="7.5" height="22" rx="3.75"/><rect x="32.25" y="27" width="7.5" height="46" rx="3.75"/><rect x="43.25" y="20" width="7.5" height="60" rx="3.75"/><rect x="54.25" y="34" width="7.5" height="32" rx="3.75"/></g><rect x="70.5" y="24" width="5" height="52" rx="2.5" fill="#FFF1E4"/></svg>`;

function page(tag) {
  const v = tag.slice(1);
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dictate for Windows: hold a key, talk, and it types</title>
<meta name="description" content="Dictate: hold Ctrl + Alt, talk, let go. Clean, punctuated text is typed into any app on Windows 10 and 11.">
<link rel="icon" href="data:image/svg+xml,${encodeURIComponent(LOGO.replace('aria-hidden="true"', 'xmlns="http://www.w3.org/2000/svg"'))}">
<style>
:root{--bg:#0a0a0b;--card:#17171a;--card2:#1e1e22;--line:#2a2a2f;--text:#f3efe9;--muted:#a3a1a8;--faint:#6f6d75;--or:#ffb072;--or2:#ff9447;--ink:#1a0f06;--warn:#ffd27a}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 500px at 50% -120px,#2a1c10 0,transparent 70%),var(--bg);color:var(--text);font:16px/1.6 "Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif}
.wrap{max-width:860px;margin:0 auto;padding:48px 22px 64px}
header{display:flex;align-items:center;gap:14px}
header svg{width:52px;height:52px}
header b{font-size:22px;letter-spacing:.2px}
h1{font-size:clamp(32px,5vw,48px);line-height:1.1;margin:40px 0 14px;letter-spacing:-.5px}
h1 span{color:var(--or)}
.lead{color:var(--muted);font-size:18px;max-width:640px;margin:0}
.cta{display:flex;flex-wrap:wrap;align-items:center;gap:16px;margin:30px 0 8px}
.btn{display:inline-flex;align-items:center;gap:10px;background:linear-gradient(180deg,var(--or),var(--or2));color:var(--ink);font-weight:700;font-size:17px;padding:14px 24px;border-radius:12px;text-decoration:none;box-shadow:0 8px 30px rgba(255,148,71,.25)}
.btn:hover{filter:brightness(1.05)}
.meta{color:var(--faint);font-size:14px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px;margin:36px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px 18px 16px}
.card h3{margin:0 0 6px;font-size:16px;color:var(--or)}
.card p{margin:0;color:var(--muted);font-size:15px}
h2{font-size:24px;margin:44px 0 14px}
ol{padding-left:22px;margin:0}
ol li{margin:0 0 12px}
kbd{background:var(--card2);border:1px solid var(--line);border-bottom-width:2px;border-radius:6px;padding:1px 7px;font:600 14px/1.5 "Segoe UI",system-ui,sans-serif;color:var(--text)}
table{width:100%;border-collapse:collapse;margin:8px 0 6px;font-size:15px}
th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--faint);font-weight:600}
a{color:var(--or)}
.note{background:#1c1710;border:1px solid #3a2c1b;border-radius:12px;padding:14px 16px;color:#e9dccb;font-size:15px;margin:18px 0}
.note b{color:var(--warn)}
footer{margin-top:52px;color:var(--faint);font-size:13px;border-top:1px solid var(--line);padding-top:18px}
</style>
</head>
<body>
<div class="wrap">
<header>${LOGO}<b>Dictate</b></header>

<h1>Hold a key, talk, let go.<br><span>It types what you meant.</span></h1>
<p class="lead">Dictate turns your voice into clean, punctuated text in any app on your PC: email, Word, Slack, your browser, anything with a cursor. Fillers, repeats and "sorry, I mean" corrections are taken out, and grammar is fixed.</p>

<div class="cta">
  <a class="btn" href="/download/Dictate-latest.zip" download>&#11015; Download Dictate ${v} for Windows</a>
  <span class="meta">Windows 10 and 11 &middot; zip, about 14 MB &middot; no installer, no admin rights</span>
</div>

<div class="grid">
  <div class="card"><h3>Works everywhere</h3><p>Hold <kbd>Ctrl</kbd> + <kbd>Alt</kbd> in any app, speak, release. The text lands where your cursor is.</p></div>
  <div class="card"><h3>Cleans up as you go</h3><p>"I I think we should, um, move it to Tuesday, sorry, Wednesday" types "I think we should move it to Wednesday."</p></div>
  <div class="card"><h3>Your English</h3><p>British, Indian, American, Australian or Canadian spelling. Add names and jargon to your word list.</p></div>
  <div class="card"><h3>Voice snippets</h3><p>Say "my email address" or "my sign-off" and Dictate types the text you saved.</p></div>
</div>

<h2>Install in 2 minutes</h2>
<ol>
  <li>Click <b>Download</b> above. Open your <b>Downloads</b> folder.</li>
  <li>Right-click <b>${fileFor(tag)}</b> and choose <b>Extract All&hellip;</b>, then <b>Extract</b>. Put it somewhere permanent, such as your Documents folder, because Dictate runs from that folder.</li>
  <li>Open the extracted <b>Dictate</b> folder and double-click <b>Dictate.exe</b>.</li>
  <li>Settings opens the first time. Paste your <b>Deepgram</b> and <b>Anthropic</b> keys (see below) and click Save.</li>
  <li>Click into any text box, hold <kbd>Ctrl</kbd> + <kbd>Alt</kbd>, talk, and let go.</li>
</ol>
<div class="note"><b>If Windows shows "Windows protected your PC":</b> click <b>More info</b>, then <b>Run anyway</b>. Dictate.exe is Python's own launcher from python.org, signed by the Python Software Foundation; Dictate itself is plain Python code you can read in the app folder.</div>
<p class="meta">Dictate lives in the tray by the clock: click its icon for History, right-click for Settings and Quit. It starts with Windows; you can turn that off in Settings.</p>

<h2>Keys you need (your own accounts)</h2>
<p class="meta" style="margin-top:-4px">Dictate has no server of its own. It talks to these services with keys you create, so you control the cost. Keys are stored encrypted in Windows Credential Manager.</p>
<table>
  <tr><th>Service</th><th>What it does</th><th>Needed</th></tr>
  <tr><td><a href="https://console.deepgram.com" rel="noopener">Deepgram</a></td><td>Turns your speech into text, live while you talk</td><td>Yes</td></tr>
  <tr><td><a href="https://console.anthropic.com" rel="noopener">Anthropic</a></td><td>Fixes grammar and punctuation (Claude)</td><td>Yes</td></tr>
  <tr><td><a href="https://console.groq.com" rel="noopener">Groq</a></td><td>Backup speech to text if Deepgram fails</td><td>Optional</td></tr>
</table>

<h2>Updating and removing</h2>
<p class="meta">To update: Quit Dictate from the tray, download again from this page, and replace the old folder. To remove: Quit from the tray, then delete the folder and the Dictate shortcut in the Start menu.</p>

<h2>Privacy</h2>
<p class="meta">Your voice goes to Deepgram (or Groq as a backup) and the transcript to Anthropic, using your own keys, only while you hold the key. Nothing is sent anywhere else, and this page collects nothing. Every dictation is kept in History on your own PC.</p>

<footer>Dictate ${v} &middot; Windows only (Mac is not supported) &middot; <a href="https://github.com/${REPO}" rel="noopener">source code</a> &middot; MIT licence</footer>
</div>
</body>
</html>`;
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response("Method not allowed", { status: 405 });
    }
    if (url.pathname === "/download/Dictate-latest.zip" || url.pathname === "/download") {
      return download(ctx);
    }
    if (url.pathname === "/version.json") {
      const tag = await latestTag(ctx);
      return Response.json({ version: tag.slice(1), file: fileFor(tag) }, { headers: { "Cache-Control": "max-age=300" } });
    }
    if (url.pathname === "/" || url.pathname === "/index.html") {
      const tag = await latestTag(ctx);
      return new Response(page(tag), {
        headers: {
          "Content-Type": "text/html; charset=utf-8",
          "Cache-Control": "max-age=300",
          "X-Content-Type-Options": "nosniff",
          "Referrer-Policy": "no-referrer",
          "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'",
        },
      });
    }
    return Response.redirect(new URL("/", url).toString(), 302);
  },
};
