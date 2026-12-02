"use strict";

// Access-code page of the public demo. Exchanges code + Turnstile token for a session cookie.

document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("access-form");
  const error = document.getElementById("error");
  const link = document.getElementById("example-link");
  if (!link.getAttribute("href")) document.getElementById("example-line").hidden = true;

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    error.hidden = true;
    const token = form.querySelector('[name="cf-turnstile-response"]');
    const body = { code: document.getElementById("code").value.trim(), token: token ? token.value : "" };
    let message = "";
    try {
      const response = await fetch("/v1/access", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(body),
        credentials: "same-origin",
        cache: "no-store",
      });
      if (response.ok) { window.location.assign("/"); return; }
      const data = await response.json().catch(() => null);
      message = data && data.error ? data.error.message : `HTTP ${response.status}`;
    } catch {
      message = "The demo server is not reachable. Please try again in a minute.";
    }
    error.textContent = message;
    error.hidden = false;
    button.disabled = false;
    if (window.turnstile) window.turnstile.reset();
  });
});
