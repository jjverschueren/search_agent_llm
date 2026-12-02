// Cloudflare Worker: demo.jjverschueren.com -> Cloud Run (*.run.app).
//
// Adds the shared secret the app requires in PUBLIC_MODE, plus the visitor's
// public host and IP (the app trusts those two only next to a valid secret).
// Variables (Worker > Settings > Variables and Secrets):
//   ORIGIN_URL    text,   e.g. https://index-search-demo-123456789.us-central1.run.app
//   PROXY_SECRET  secret, same value as the PROXY_SECRET secret in Cloud Run

const INTERNAL = ["host", "x-demo-proxy-secret", "x-demo-host", "x-demo-client-ip"];

export default {
  async fetch(request, env) {
    const incoming = new URL(request.url);
    const target = new URL(incoming.pathname + incoming.search, env.ORIGIN_URL);

    const headers = new Headers(request.headers);
    for (const name of INTERNAL) headers.delete(name); // never trust a client copy
    headers.set("X-Demo-Proxy-Secret", env.PROXY_SECRET);
    headers.set("X-Demo-Host", incoming.hostname);
    headers.set("X-Demo-Client-IP", request.headers.get("CF-Connecting-IP") || "");

    const init = { method: request.method, headers, redirect: "manual" };
    if (request.method !== "GET" && request.method !== "HEAD") init.body = request.body;

    const upstream = await fetch(target, init);
    const response = new Response(upstream.body, upstream);
    response.headers.set("Strict-Transport-Security", "max-age=31536000");
    return response;
  },
};
