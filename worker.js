const FEED_URL =
  "https://github.com/Loungechill/avtoruspvz/releases/latest/download/feed.xml";

export default {
  async fetch(request) {
    const { pathname } = new URL(request.url);
    if (!["/", "/feed.xml"].includes(pathname)) {
      return new Response("Not found", { status: 404 });
    }
    if (!["GET", "HEAD"].includes(request.method)) {
      return new Response("Method not allowed", {
        status: 405,
        headers: { Allow: "GET, HEAD" },
      });
    }

    try {
      const source = await fetch(FEED_URL, {
        method: request.method,
        redirect: "follow",
        headers: { "Accept-Encoding": "identity" },
        cf: { cacheTtl: 900, cacheEverything: true },
      });
      if (source.status !== 200) {
        if (source.body) await source.body.cancel();
        return new Response("Feed temporarily unavailable", {
          status: 503,
          headers: { "Retry-After": "300", "Cache-Control": "no-store" },
        });
      }

      const headers = new Headers({
        "Content-Type": "application/xml; charset=utf-8",
        "Cache-Control": "public, max-age=900",
      });
      for (const name of ["last-modified", "etag"]) {
        const value = source.headers.get(name);
        if (value) headers.set(name, value);
      }

      return new Response(request.method === "HEAD" ? null : source.body, { headers });
    } catch {
      return new Response("Feed temporarily unavailable", {
        status: 503,
        headers: { "Retry-After": "300", "Cache-Control": "no-store" },
      });
    }
  },
};
