# Repeatable browser checks

Use the project's installed Playwright and verify its [Headless Shell](https://playwright.dev/docs/browsers#chromium-headless-shell) revision and executable before launching. Check the project's Playwright CLI with `install --dry-run --only-shell chromium` if needed. Inspect launch overrides in the test and its config. Keep headless mode, omit channel and executable overrides, and pass `--mute-audio`. Do not substitute a full browser when the shell is missing.

## Windows desktop isolation

From the project directory, pass the outer command of the finite graphical stage to the [launcher](../scripts/private-desktop.py). Set `$skill` to the installed skill directory. Use a real executable, for example Node with the project's test CLI.

```powershell
$private = Join-Path $skill 'scripts/private-desktop.py'
python -I -B $private node.exe .\test.mjs
if ($LASTEXITCODE -ne 0) { throw "Test failed ($LASTEXITCODE)" }
```

Prepare data and builds first. Submit once and wait. Use one worker unless concurrency is the subject. Do not wrap a runner twice or queue a server that waits for instructions. The default queue admits one runner per Windows user. Its tickets live under `~/.agents/browser-queue`. An optional user policy can configure a shared queue. A wait timeout exits with 75 before launch. After launch the runner's exit code is preserved.

If multiple callers need an exclusive resource, pass the same `--resource key` before the executable. A transient lock may instead use its absolute path. Acquire the actual lock inside the runner only when ready, fail promptly on conflict and release it in cleanup. Never hold it while queuing.

The launcher binds the runner and ordinary descendants to a Windows job. A browser that was already running stays outside it. The preflight checks literal arguments, direct scripts and up to 16 JavaScript or TypeScript sibling imports, reading up to one MiB per file. It cannot see every dynamic import, indirect launch or app handler. It is a guard against mistakes. Only run trusted code.

## Pointer lock and capture

Check the [example](../examples/check.mjs) and [helper](../scripts/guarded-context.mjs). On Windows set `PW_HEADLESS_SHELL` to the verified absolute executable path. Call `requirePrivateDesktop()` before launching. For each independent case use `await guardedContext(browser, options)`. It checks that a window belonging to the actual browser PID is on this runner's desktop and that the executable matches. A ticket alone cannot prove either fact.

The helper installs a [document initialization script](https://playwright.dev/docs/api/class-browsercontext#browser-context-add-init-script) before navigation. It simulates the lock, unlock and change event and refuses standard fullscreen. Call `await verifySimulation(frame)` after every navigation and before input, including start and resume. For a popup or frame verify that target separately. If it fails, close the owned context without sending input.

This checks application state. It cannot establish native relative motion, capture, user activation, permissions or fullscreen behavior. Restrict it to trusted fixtures. Use a separate OS session for native confinement. For ordinary drag checks on an isolated page pair `mouse.down()` with `mouse.up()` in `finally`. Stop on focus loss or confinement. Never reset the system cursor globally.

### Python on Windows

For synchronous Playwright, add the installed skill's absolute scripts directory to the runner's import path. Use these imports directly. Set the same verified shell variable and queue the script with `python -I -B $private python.exe -B .\test.py`. An arbitrary init script cannot prove desktop ownership.

```python
from guarded_context import require_private_desktop, guarded_context, verify_simulation

require_private_desktop()
browser = playwright.chromium.launch(headless=True, args=["--enable-gpu", "--mute-audio"])
try:
    context = guarded_context(browser)
    page = context.new_page()
    page.goto(url)
    verify_simulation(page)
    page.get_by_role("button", name="Start").click()
finally:
    browser.close()
```

Reading Chromium's executable path does not identify the process the headless launch actually starts. Leave launch overrides unset. The guard checks the running PID against the verified shell. Repeat `verify_simulation(frame)` before resume and each subsequent input.

## Screen and page size

Size the CSS viewport on a new context. Keep screen emulation, motion preference and device scale explicit when relevant. The launcher supplies primary monitor pixels as `BROWSER_USE_SCREEN_WIDTH` and `BROWSER_USE_SCREEN_HEIGHT` for window hints. Preserve shared windows unchanged.

## Check the renderer

Use `--enable-gpu` when testing hardware rendering. Read the renderer from the actual WebGL context using `WEBGL_debug_renderer_info` when available. Report missing evidence or a software renderer. Keep the renderer fixed for comparisons.

### Measure a batch

Measure admission wait separately from browser startup, page work and cleanup. Reuse one shell and close each context in `finally`. Finish live assertions and save downloads before closing. Compare files and encode video after release. Inspect any reported leftover temp directory after its writers exit.
