/**
 * daangn-alert.neoworks.us: pass-through to the 당근 알림 container on ubuntu@server,
 * behind Caddy on main. Adds the origin header so the nip.io origin answers, forwards
 * the session cookie and form bodies, and never edge-caches pages or the health check.
 */
const PASS = ["accept", "accept-language", "content-type", "user-agent", "cookie", "referer",
  "origin", "cache-control", "x-csrf-token",
  "x-state-token"];

const CACHEABLE = /^\/static\//;

function originHeaders(request, env) {
  const headers = new Headers();
  for (const name of PASS) {
    const v = request.headers.get(name);
    if (v) headers.set(name, v);
  }
  headers.set("X-Daangn-Proxy", env.ORIGIN_SECRET);
  headers.set("X-Forwarded-Proto", "https");
  const ip = request.headers.get("cf-connecting-ip");
  if (ip) headers.set("X-Client-IP", ip);
  return headers;
}

function outHeaders(res, pathname) {
  const headers = new Headers();
  for (const [k, v] of res.headers) {
    // Set-Cookie must survive (admin login); hop-by-hop headers must not.
    if (k === "set-cookie" || k === "content-type" || k === "location" || k === "cache-control") {
      headers.append(k, v);
    }
  }
  headers.set("X-Robots-Tag", "noindex");
  if (!CACHEABLE.test(pathname)) headers.set("Cache-Control", "no-store");
  return headers;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const target = new URL(url.pathname + url.search, env.ORIGIN);
    const init = {
      method: request.method,
      headers: originHeaders(request, env),
      redirect: "manual",
    };
    if (request.method !== "GET" && request.method !== "HEAD") {
      init.body = await request.arrayBuffer();
    }
    let res;
    try {
      res = await fetch(target.toString(), init);
    } catch (e) {
      return new Response("origin unreachable", { status: 502 });
    }
    return new Response(res.body, { status: res.status, statusText: res.statusText, headers: outHeaders(res, url.pathname) });
  },
};
