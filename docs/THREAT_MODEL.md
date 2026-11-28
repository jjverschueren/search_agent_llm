# Threat model

Scope: a single-user tool that runs on the analyst's own machine.

| Threat | Control |
| --- | --- |
| Another website drives the local API from the user's browser (CSRF, DNS rebinding) | The API accepts only loopback `Host` headers and same-origin (or absent) `Origin`. The server binds to 127.0.0.1. |
| Malicious text in a catalog or source response steers an agent (prompt injection) | Tool results are wrapped as `untrusted_tool_data`. Scouts can only call two read-only catalog tools. Selections must be grounded in tool output. The model never writes files or chooses URLs. |
| Hallucinated series codes or filters | Grounding check against codes and filter values the tools returned, then an AI identity check and an exact re-download on the real data. |
| Runaway model cost | A per-run and per-plan budget. Each call reserves its worst-case cost first. Bounded scout turns, a bounded run time, at most two concurrent runs. |
| Key leakage | Keys live only in `.env` (git-ignored, with a tracked-file guard in CI). Provider and source errors are reduced to short messages with keys redacted. Request text is redacted before it reaches the model. |
| XSS through data shown in the page | Strict Content-Security-Policy (`script-src 'self'`, no inline code). All data is rendered with `textContent` and DOM nodes; a test asserts the script has no `innerHTML`. |
| Path traversal through run or file names | Run IDs are matched against a strict pattern, and downloadable files come from a fixed whitelist. |

Not in scope: multi-user authentication, hosted deployment, or defending against a
compromised upstream data source (a second, independent source would be needed for that).
