"""First-run key setup. --ai needs COHERE_API_KEY or OPENROUTER_API_KEY; with
neither, run.sh asks in the terminal (python keysetup.py), and if that's
skipped the config page's port serves a small form for one. Either way the key
is checked with its provider, saved to .env and put in the environment."""

import getpass
import json
import logging
import os
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger(__name__)

PROVIDERS = {"cohere": "COHERE_API_KEY", "openrouter": "OPENROUTER_API_KEY"}


def load_env(path: Path):
    """KEY=value lines from .env (gitignored), for API keys. These win over
    the shell's environment: a key exported in ~/.bashrc can be an old one."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        if sep and key and not key.startswith("#"):
            os.environ[key.strip()] = value.strip().strip("'\"")


def missing() -> bool:
    return not any(os.getenv(name) for name in PROVIDERS.values())


def check_key(provider: str, key: str) -> str:
    """'' if the provider accepts the key, otherwise why not."""
    if provider == "cohere":
        req = urllib.request.Request("https://api.cohere.com/v1/check-api-key", data=b"", method="POST")
    else:
        req = urllib.request.Request("https://openrouter.ai/api/v1/key")
    req.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            data = json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return "That key was turned down. Check it was copied whole."
        return f"The provider answered {e.code}; try again in a moment."
    except (urllib.error.URLError, TimeoutError) as e:
        return f"Couldn't reach the provider ({getattr(e, 'reason', e)}). Is this computer online?"
    if provider == "cohere" and not data.get("valid", True):
        return "Cohere says that key isn't valid."
    return ""


def save_key(env_path: Path, name: str, key: str):
    """Sets NAME=key in .env: in place of an empty or old NAME= line, else
    appended. A missing .env starts from .env.example."""
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8-sig").splitlines()
    else:
        example = env_path.with_name(".env.example")
        lines = example.read_text(encoding="utf-8").splitlines() if example.exists() else []
    for i, line in enumerate(lines):
        if line.strip().removeprefix("export ").partition("=")[0].strip() == name:
            lines[i] = f"{name}={key}"
            break
    else:
        lines.append(f"{name}={key}")
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        env_path.chmod(0o600)
    except OSError:
        pass
    os.environ[name] = key


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Medusa: add an API key</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<style>
  :root { --bg:#f5f4f0; --card:#fff; --text:#1d1d1b; --muted:#6b6a65; --line:#e2e0d9;
          --accent:#e9b949; --accent-text:#1d1606; --link:#2f6fdb; --danger:#c0392b; --ok:#2e8b57; --field:#fbfaf7; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#161614; --card:#212120; --text:#ecebe6; --muted:#9c9a93; --line:#34332f;
            --link:#6b9cf0; --danger:#e5675a; --ok:#5cbf86; --field:#1b1b1a; } }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--text);
         font:15px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  main { max-width:520px; margin:0 auto; padding:48px 16px; }
  h1 { font-size:22px; margin:0 0 16px; }
  section { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:20px; }
  a { color:var(--link); }
  p { margin:0 0 12px; }
  .hint { color:var(--muted); font-size:13px; }
  fieldset { border:0; padding:0; margin:0 0 14px; display:grid; gap:8px; }
  label.choice { display:flex; gap:10px; align-items:flex-start; padding:10px 12px; border:1px solid var(--line);
                 border-radius:8px; cursor:pointer; }
  label.choice:has(input:checked) { border-color:var(--accent); }
  label.choice span { display:block; }
  input[type=password] { width:100%; font:inherit; padding:9px 10px; border:1px solid var(--line);
                         border-radius:8px; background:var(--field); color:var(--text); margin:4px 0 14px; }
  button { font:inherit; font-weight:600; padding:9px 18px; border-radius:8px; border:1px solid var(--accent);
           background:var(--accent); color:var(--accent-text); cursor:pointer; }
  button:disabled { opacity:.6; cursor:default; }
  #msg { margin:12px 0 0; min-height:1.4em; }
  #msg.err { color:var(--danger); } #msg.ok { color:var(--ok); }
</style></head>
<body><main>
<h1>Medusa needs an API key</h1>
<section>
<p>The talking heads reply through Cohere or OpenRouter. Paste a key for either one.
It's saved to <code>server/.env</code> on this computer, and the server carries on starting.</p>
<form id="f">
<fieldset>
  <label class="choice"><input type="radio" name="provider" value="cohere" checked>
    <span><b>Cohere</b><span class="hint">Command A+ replies and Cohere Transcribe.
    <a href="https://dashboard.cohere.com/api-keys" target="_blank" rel="noopener">Get a key</a></span></span></label>
  <label class="choice"><input type="radio" name="provider" value="openrouter">
    <span><b>OpenRouter</b><span class="hint">GLM, DeepSeek, Qwen or gpt-oss replies; speech-to-text stays local.
    <a href="https://openrouter.ai/settings/keys" target="_blank" rel="noopener">Get a key</a></span></span></label>
</fieldset>
<label for="key">API key</label>
<input id="key" type="password" autocomplete="off" spellcheck="false" required>
<button id="go">Save and start</button>
<p id="msg" role="status"></p>
</form>
</section>
<p class="hint" style="margin-top:12px">You can add the other key later in <code>server/.env</code>.</p>
</main>
<script>
const f = document.getElementById("f"), msg = document.getElementById("msg"), go = document.getElementById("go");
function say(text, kind) { msg.textContent = text; msg.className = kind || ""; }
async function waitForConfig() {
  // The real config page takes this port once the models have loaded.
  for (;;) {
    await new Promise(r => setTimeout(r, 1500));
    try { const r = await fetch("/api/stage", {cache: "no-store"}); if (r.ok) { location.replace("/"); return; } } catch (e) {}
  }
}
f.addEventListener("submit", async e => {
  e.preventDefault();
  go.disabled = true; say("Checking the key…");
  try {
    const r = await fetch("/setup/key", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({provider: f.provider.value, key: document.getElementById("key").value.trim()})});
    const data = await r.json();
    if (!r.ok) { say(data.error || "That didn't work.", "err"); go.disabled = false; return; }
    say("Saved. Loading the models; this page opens the config page when they're ready…", "ok");
    waitForConfig();
  } catch (err) { say("The server stopped answering: " + err, "err"); go.disabled = false; }
});
</script>
</body></html>
"""


def ask_in_browser(env_path: Path, host: str, port: int, open_browser: bool = True):
    """Serves the key form on host:port until a working key is saved; blocks."""
    done = threading.Event()
    favicon = Path(__file__).parent / "web" / "favicon.svg"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code: int, body: bytes, kind: str):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/favicon.svg" and favicon.exists():
                self._send(200, favicon.read_bytes(), "image/svg+xml")
            elif self.path.startswith("/api/"):
                self._send(503, b'{"error": "starting"}', "application/json")
            else:
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")

        def do_POST(self):
            if self.path != "/setup/key":
                return self._send(404, b"{}", "application/json")
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                body = {}
            provider, key = body.get("provider"), str(body.get("key") or "").strip()
            if done.is_set():
                return self._send(200, b'{"ok": true}', "application/json")
            if provider not in PROVIDERS or not key or any(c.isspace() for c in key):
                return self._json(400, {"error": "Pick a provider and paste a key (one line, no spaces)."})
            problem = check_key(provider, key)
            if problem:
                return self._json(400, {"error": problem})
            save_key(env_path, PROVIDERS[provider], key)
            log.info("%s saved to %s", PROVIDERS[provider], env_path)
            self._json(200, {"ok": True})
            done.set()

        def _json(self, code: int, obj):
            self._send(code, json.dumps(obj).encode(), "application/json")

    server = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True, name="key-setup").start()
    url = f"http://localhost:{port}"
    log.warning("no COHERE_API_KEY or OPENROUTER_API_KEY: add one at %s", url)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    done.wait()
    server.shutdown()
    server.server_close()


CHOICES = [("cohere", "Cohere", "https://dashboard.cohere.com/api-keys",
            "Command A+ replies (and Cohere Transcribe speech-to-text off a Mac)"),
           ("openrouter", "OpenRouter", "https://openrouter.ai/settings/keys",
            "GLM, DeepSeek, Qwen or gpt-oss replies; speech-to-text stays local"),
           (None, "None for now", "", "add one later in the browser, on the config page's port")]


def ask_in_terminal(env_path: Path) -> bool:
    """A menu: Cohere, OpenRouter or none for now (the server then shows the
    form in the browser). Asks for the chosen key until it works; an empty
    key goes back to the menu. True if one was saved."""
    print("\nMedusa needs an API key for its replies. Which one do you have?")
    for i, (_, name, url, what) in enumerate(CHOICES, 1):
        print(f"  {i}) {name}: {what}" + (f"\n     get one at {url}" if url else ""))
    try:
        while True:
            pick = input(f"Choose 1-{len(CHOICES)}: ").strip()
            if not (pick.isdigit() and 1 <= int(pick) <= len(CHOICES)):
                continue
            provider, name = CHOICES[int(pick) - 1][:2]
            if provider is None:
                return False
            while True:
                key = getpass.getpass(f"{name} API key (hidden as you paste; Enter to go back): ").strip()
                if not key:
                    break
                problem = check_key(provider, key)
                if problem:
                    print(f"  {problem}")
                    continue
                save_key(env_path, PROVIDERS[provider], key)
                print(f"  Saved as {PROVIDERS[provider]} in {env_path} ({key[:6]}...{key[-4:]}).")
                return True
    except (EOFError, KeyboardInterrupt):
        print()
        return False


if __name__ == "__main__":
    # run.sh: ask for a key only if .env (or the shell) has none.
    env = Path(__file__).parent / ".env"
    load_env(env)
    if missing() and sys.stdin.isatty():
        ask_in_terminal(env)
