"""
PlayDesi Player — Flask server

Routes:
  GET /                        → index.html (browse page)
  GET /player                  → player.html
  GET /api/shows?url=<url>     → JSON list of shows from a listing page
  GET /api/episodes?url=<url>  → JSON list of episodes from a show page
  GET /api/stream?url=<url>    → JSON {streams:[{label,stream_url,embed_host}], title, error}
  GET /proxy?url=<stream_url>  → Stream proxy (for hosts that check Referer)

Run:
  python app.py
  # → http://0.0.0.0:5000
"""

import logging
import os
from urllib.parse import unquote, urlparse

import requests
from flask import Flask, jsonify, request, Response, send_from_directory, stream_with_context

import scraper as site_scraper

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)

app = Flask(__name__, static_folder="static", template_folder="static")

# ------------------------------------------------------------------
# Proxy security: only these domains may be fetched through our proxy.
# Add more as new embed hosts are discovered.
# ------------------------------------------------------------------
PROXY_ALLOWED_DOMAINS = {
    "dood.watch", "doodstream.com", "dood.re", "dood.la",
    "streamtape.com", "streamtape.to",
    "voe.sx",
    "mixdrop.co", "mixdrop.to",
    # CDN / delivery domains these hosts use (add as needed)
    "ds2play.com", "doods.pro",
}

PROXY_ALLOWED_CONTENT_TYPES = {
    "video/", "audio/",
    "application/x-mpegurl",
    "application/vnd.apple.mpegurl",
    "application/octet-stream",  # some CDNs use this for video
    "binary/octet-stream",
}

MAX_PROXY_SIZE = 50 * 1024 * 1024  # 50 MB (covers large m3u8 playlists; segments are fetched client-side)


def _proxy_domain_allowed(url):
    host = urlparse(url).netloc.lstrip("www.")
    if host in PROXY_ALLOWED_DOMAINS:
        return True
    # Allow subdomains of whitelisted domains
    return any(host.endswith("." + d) for d in PROXY_ALLOWED_DOMAINS)


# ------------------------------------------------------------------
# Page routes
# ------------------------------------------------------------------

@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/player")
def player():
    return send_from_directory(app.static_folder, "player.html")


@app.route("/manifest.json")
def manifest():
    return send_from_directory(app.static_folder, "manifest.json")


@app.route("/sw.js")
def service_worker():
    resp = send_from_directory(app.static_folder, "sw.js")
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


# ------------------------------------------------------------------
# API routes
# ------------------------------------------------------------------

@app.route("/api/shows")
def api_shows():
    url = unquote(request.args.get("url", "https://playdesi.info/"))
    shows = site_scraper.get_shows(url)
    return jsonify({"shows": shows, "source_url": url})


@app.route("/api/episodes")
def api_episodes():
    url = request.args.get("url")
    if not url:
        return jsonify({"error": "Missing 'url' parameter"}), 400
    episodes = site_scraper.get_episodes(unquote(url))
    return jsonify({"episodes": episodes})


@app.route("/api/stream")
def api_stream():
    """
    Returns ALL streams for an episode:
      {
        "streams": [
          {"label": "Server 1", "stream_url": "...", "embed_host": "dood.watch"},
          {"label": "Server 2", "stream_url": "...", "embed_host": "streamtape.com"},
        ],
        "title": "Episode Title",
        "error": null
      }
    """
    url = request.args.get("url")
    if not url:
        return jsonify({"error": "Missing 'url' parameter"}), 400
    result = site_scraper.get_stream_urls(unquote(url))
    status = 200 if result["streams"] else 502
    return jsonify(result), status


# ------------------------------------------------------------------
# Stream proxy — bypasses Referer checks on video hosts
# SECURITY: Only whitelisted streaming domains are proxied.
# ------------------------------------------------------------------

PROXY_REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    "Accept": "*/*",
    "Accept-Encoding": "identity",
}


@app.route("/proxy")
def proxy():
    url = request.args.get("url")
    if not url:
        return "Missing 'url' parameter", 400
    url = unquote(url)

    # Security: reject requests to non-whitelisted domains
    if not _proxy_domain_allowed(url):
        logger.warning("Proxy denied for domain: %s", urlparse(url).netloc)
        return "Proxy denied: domain not allowed", 403

    referer = request.args.get("referer", "https://playdesi.info/")
    headers = {**PROXY_REQUEST_HEADERS, "Referer": referer}

    try:
        upstream = requests.get(url, headers=headers, stream=True, timeout=30)
        upstream.raise_for_status()
    except Exception as exc:
        logger.error("Proxy error for %s: %s", url, exc)
        return "Proxy error fetching stream", 502

    content_type = upstream.headers.get("Content-Type", "application/octet-stream").lower()

    # Security: only allow video/audio content types
    if not any(content_type.startswith(t) for t in PROXY_ALLOWED_CONTENT_TYPES):
        upstream.close()
        logger.warning("Proxy denied content-type: %s for %s", content_type, url)
        return "Proxy denied: unsupported content type", 415

    # Check Content-Length before streaming (fast reject for oversized files)
    declared_size = int(upstream.headers.get("Content-Length", 0))
    if declared_size > MAX_PROXY_SIZE:
        upstream.close()
        return "Stream too large for proxy", 413

    def generate():
        received = 0
        for chunk in upstream.iter_content(chunk_size=65536):
            if chunk:
                received += len(chunk)
                if received > MAX_PROXY_SIZE:
                    break
                yield chunk

    response = Response(
        stream_with_context(generate()),
        status=upstream.status_code,
        content_type=content_type,
    )
    for header in ("Content-Length", "Content-Range", "Accept-Ranges"):
        if header in upstream.headers:
            response.headers[header] = upstream.headers[header]
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("DEBUG", "false").lower() == "true"
    print(f"\n  PlayDesi Player running at http://0.0.0.0:{port}\n")
    print(f"  On your iPhone: open Safari → http://<this-machine-ip>:{port}")
    print("  Then tap Share → Add to Home Screen for app-like experience\n")
    app.run(host="0.0.0.0", port=port, debug=debug)
