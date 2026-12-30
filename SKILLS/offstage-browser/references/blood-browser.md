# Single checks on local content

To confirm a static heading or an attribute in a fixture, read the source first. When the result depends on a script, choose a trusted local DOM tool if it can answer the question in one invocation. Keep untrusted pages, personal data and authenticated backends out of experimental engines. Check external scripts and requests even for a local file.

One optional tool is [Blood Browser](https://github.com/context-dot-dev/blood-browser). Verify its origin, binary and installed commands before using it. Follow any user policy for permitted inputs. Do not install or update it as a side effect of a check.

Use the target browser for pixels, input, timing and compatibility. A successful DOM extraction says nothing about visual fidelity in another renderer.
