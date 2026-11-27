"""One head in a Google Meet call as a member of its own: Chrome (driven by
Playwright) opens the call, web/meetbot.js swaps its mic and camera for the
head's voice and animated face, and the head joins the room like a stage head.
The server runs one of these per head (meet.py); this joins as a guest, so
someone on the call has to admit it.

Settings come as JSON on stdin: {url, title, device_id, ws, face, images}.
Progress goes to stdout as JSON lines: {"status": ..., "detail": ...}.
Ends (leaving the call) on SIGTERM, when the call ends, or if it's turned away.
"""

import asyncio
import json
import signal
import sys
from pathlib import Path

from playwright.async_api import TimeoutError as PlaywrightTimeout, async_playwright

WEB = Path(__file__).parent / "web"
# Without "Headless", which Meet turns away.
USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/128.0.0.0 Safari/537.36")
ADMIT_WAIT_S = 600  # how long to wait for someone to let it in
# What Meet says when it won't have us, or once we're out.
TURNED_AWAY = ("You can't join this video call", "denied your request", "You've been removed",
               "No one responded to your request", "Check your meeting code", "Invalid video call name")
CALL_OVER = ("You left the meeting", "The call has ended", "You've been removed", "Returning to home screen")


def report(status: str, detail: str = ""):
    print(json.dumps({"status": status, "detail": detail}), flush=True)


async def click(page, *names: str, timeout: float = 500) -> bool:
    """Clicks the first visible, enabled button with one of these names."""
    for name in names:
        button = page.get_by_role("button", name=name, exact=False)
        try:
            if await button.first.is_visible(timeout=timeout) and await button.first.is_enabled():
                await button.first.click(timeout=2000)
                return True
        except PlaywrightTimeout:
            pass
    return False


async def page_says(page, phrases) -> str:
    text = await page.evaluate("document.body ? document.body.innerText : ''")
    return next((p for p in phrases if p in text), "")


async def join(page, title: str, shots: str = "") -> bool:
    """Through the green room: our name, then Ask to join; True once in the call."""
    report("joining")
    asked = False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + ADMIT_WAIT_S
    while loop.time() < deadline:
        if why := await page_says(page, TURNED_AWAY):
            report("turned away", why)
            return False
        if await page.get_by_role("button", name="Leave call").count():
            report("in the call")
            return True
        await click(page, "Got it", "Dismiss")
        name = page.get_by_placeholder("Your name").first
        try:
            if await name.is_visible(timeout=500) and not await name.input_value():
                await name.fill(title, timeout=2000)
        except PlaywrightTimeout:
            pass  # still sliding in; next time round
        if shots:
            await page.screenshot(path=str(Path(shots) / "meetbot.png"))
        if not asked and await click(page, "Ask to join", "Join now", "Join anyway", "Switch here"):
            asked = True
            report("waiting to be admitted", "someone on the call has to let them in")
        await asyncio.sleep(1)
    report("turned away", "nobody let them in")
    return False


async def main():
    cfg = json.loads(sys.stdin.read())
    script = ("window.__MEDUSA = " + json.dumps(cfg) + ";\n(() => {\n"
              + (WEB / "face.js").read_text(encoding="utf-8") + "\n"
              + (WEB / "meetbot.js").read_text(encoding="utf-8") + "\n})();")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=cfg.get("headless", True), args=[
            "--autoplay-policy=no-user-gesture-required", "--use-fake-ui-for-media-stream",
            "--disable-blink-features=AutomationControlled", "--window-size=1280,800"])
        context = await browser.new_context(user_agent=USER_AGENT, viewport={"width": 1280, "height": 800},
                                            permissions=["microphone", "camera"], bypass_csp=True, locale="en-US")
        await context.add_init_script(script=script)
        page = await context.new_page()
        page.on("console", lambda m: m.text.startswith("[medusa]") and report("page", m.text[9:]))
        try:
            await page.goto(cfg["url"], wait_until="domcontentloaded", timeout=30000)
            joining = asyncio.ensure_future(join(page, cfg["title"], cfg.get("shots", "")))
            stopping = asyncio.ensure_future(stop.wait())
            await asyncio.wait([joining, stopping], return_when=asyncio.FIRST_COMPLETED)
            if stopping.done() or not joining.result():
                joining.cancel()
                return
            while not stop.is_set():
                if why := await page_says(page, CALL_OVER):
                    report("left", why)
                    return
                try:
                    await asyncio.wait_for(stop.wait(), timeout=2)
                except asyncio.TimeoutError:
                    pass
            await click(page, "Leave call", timeout=1000)
            report("left", "asked to leave")
        except Exception as e:
            report("failed", f"{type(e).__name__}: {e}")
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
