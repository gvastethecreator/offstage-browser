"""Windows Playwright sync API. Reuse the Node simulation and launcher checks."""
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent


def _verify(*args):
    return subprocess.check_output(
        [sys.executable, "-I", "-B", str(HERE / "private-desktop.py"), "--verify-desktop", *args],
        encoding="utf-8", timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
    )


def require_private_desktop():
    _verify()
    shell = Path(os.environ["PW_HEADLESS_SHELL"]).resolve(strict=True)
    if shell.name.lower() != "chrome-headless-shell.exe":
        raise RuntimeError("Expected the verified Playwright Headless Shell.")
    return shell


def guarded_context(browser, **options):
    shell = require_private_desktop()
    session = browser.new_browser_cdp_session()
    try:
        processes = session.send("SystemInfo.getProcessInfo")["processInfo"]
        pid = next(p["id"] for p in processes if p["type"] == "browser")
        if not shell.samefile(json.loads(_verify(str(pid)))):
            raise RuntimeError("Unexpected executable. Stop before input.")
    finally:
        session.detach()
    source = (HERE / "guarded-context.mjs").read_text(encoding="utf-8")
    start = source.index("function installSimulation()")
    end = source.index("\nexport async function guardedContext", start)
    context = browser.new_context(**options)
    try:
        context.add_init_script(script="(" + source[start:end] + ")()")
        return context
    except BaseException:
        context.close()
        raise


def verify_simulation(frame):
    if not frame.evaluate("""typeof window.__simulatedPointerLock === 'function' &&
            window.__simulatedPointerLock === Element.prototype.requestPointerLock"""):
        raise RuntimeError("Missing pointer lock simulation. Stop before input.")
