# Working with a browser CLI

Use the installed client's help to confirm supported flags. For an authorized, isolated session, scope an interactive snapshot to the smallest useful container. Refresh references after navigation. Before taking a screenshot, verify the visible result and exclude unrelated personal data.

## Shared sessions

A debugging port gives every local process that can reach it control of the signed-in profile. Use only a separately created automation profile and a loopback listener. Confirm both with the owner before attaching. Do not turn on debugging for the everyday profile, expose it on the network, list unrelated tabs or copy session data. See [Chrome's debugging guidance](https://developer.chrome.com/blog/remote-debugging-port).

Use an integration with per-tab targeting. A new tab can take focus, so confirm the integration can create one in the background first. Otherwise request an authorized existing target or stop. For a CLI supporting labels and pinned tabs, bind a unique task session to a unique label and check a non-sensitive marker before each write.

```powershell
agent-browser --session $session --cdp $port tab new --label $label $url
if ($LASTEXITCODE -ne 0) { throw 'No task tab' }
agent-browser --session $session --pin-tab is visible $marker
```

Set the variables from approved, non-secret values. Continue only if the marker is visible on the correct origin. If the target disappears, stop. Never fall through to the first available tab. Use `tab close $label` only for a tab you created. Never close the shared browser or change its downloads, audio or viewport. Selecting a tab limits your actions. It does not reduce the permissions of the debugging endpoint.

## Headless Shell on Windows

Use a [queued Playwright run](playwright.md#windows-desktop-isolation) for local tests. An attached server keeps its original desktop even when the client runs in the queue. Never run a long-lived CLI daemon inside a turn. A separate CLI session name alone provides no desktop isolation.

## Diagnostics

Collect one failed request, selected console errors or a bounded trace as needed. Redact sensitive fields. Read back non-sensitive results after filling a field. Use the installed [command reference](https://agent-browser.dev/commands) for supported snapshot and batch options. Do not ask another agent to drive the browser.
