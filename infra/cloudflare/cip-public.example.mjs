/**
 * Example only. The deployed Worker is cip-public. The real script is uploaded
 * with an API token that is not stored in this repo.
 *
 * Blocks API docs at the edge, forwards the visitor host, and rewrites a
 * Location that points at the loopback origin.
 */
const BLOCKED = new Set(["/docs", "/redoc", "/openapi.json"]);

function normalisedPath(pathname) {
  if (pathname.length > 1 && pathname.endsWith("/")) return pathname.slice(0, -1);
  return pathname;
}

function publicLocation(location, publicOrigin) {
  let target;
  try {
    target = new URL(location, publicOrigin);
  } catch {
    return location;
  }
  const host = target.hostname;
  if (host !== "localhost" && host !== "127.0.0.1" && host !== "0.0.0.0") return location;
  const next = new URL(publicOrigin);
  next.pathname = target.pathname;
  next.search = target.search;
  next.hash = target.hash;
  return next.toString();
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = normalisedPath(url.pathname);
    if (BLOCKED.has(path)) {
      return new Response("Not found", { status: 404, headers: { "content-type": "text/plain; charset=utf-8" } });
    }
    const headers = new Headers(request.headers);
    headers.set("X-Forwarded-Host", url.host);
    headers.set("X-Forwarded-Proto", url.protocol.replace(":", ""));
    const ip = request.headers.get("CF-Connecting-IP") || "";
    const prior = request.headers.get("X-Forwarded-For") || "";
    headers.set("X-Forwarded-For", prior && prior !== ip ? prior + ", " + ip : ip);
    const target = new URL(url.pathname + url.search, "http://" + url.host);
    const init = { method: request.method, headers, redirect: "manual" };
    if (request.method !== "GET" && request.method !== "HEAD") init.body = request.body;
    const response = await env.ORIGIN.fetch(new Request(target, init));
    const location = response.headers.get("Location");
    if (!location) return response;
    const rewritten = publicLocation(location, url.origin);
    if (rewritten === location) return response;
    const out = new Headers(response.headers);
    out.set("Location", rewritten);
    return new Response(response.body, { status: response.status, statusText: response.statusText, headers: out });
  },
};
