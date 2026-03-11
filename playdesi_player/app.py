"""
PlayDesi Player — Flask server

Routes:
  GET /                       → index.html (browse page)
  GET /player                 → player.html
  GET /api/shows?url=<url>    → JSON list of shows from a listing page
  GET /api/episodes?url=<url> → JSON list of episodes from a show page
  GET /api/stream?url=<url>   → JSON {stream_url, title, embed_host, error}
  GET /proxy?url=<stream_url> → Stream proxy (for hosts that check Referer)

Run:
  python app.py
  # → http://0.0.0.0:5000
"""

import logging
import os
from urllib.parse import unquote

import requests
from flask import Flask, jsonify, render_template, request, Response, send_from_directory, stream_with_context

import scraper as site_scraper

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)

app = Flask(__name__, static_folder="static", template_folder="static")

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
    url = request.args.get("url", "https://playdesi.info/")
    url = unquote(url)
    shows = site_scraper.get_shows(url)
    return jsonify({"shows": shows, "source_url": url})


@app.route("/api/episodes")
def api_episodes():
    url = request.args.get("url")
    if not url:
        return jsonify({"error": "Missing 'url' parameter"}), 400
    url = unquote(url)
    episodes = site_scraper.get_episodes(url)
    return jsonify({"episodes": episodes, "source_url": url})


@app.route("/api/stream")
def api_stream():
    url = request.args.get("url")
    if not url:
        return jsonify({"error": "Missing 'url' parameter"}), 400
    url = unquote(url)
    result = site_scraper.get_stream_url(url)
    status = 200 if result["stream_url"] else 502
    return jsonify(result), status


# ------------------------------------------------------------------
# Stream proxy — bypasses Referer checks on video hosts
# ------------------------------------------------------------------

PROXY_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    "Accept": "*/*",
    "Accept-Encoding": "identity",
}

MAX_PROXY_SIZE = 50 * 1024 * 1024  # 50 MB cap for m3u8 playlists / small segments


@app.route("/proxy")
def proxy():
    url = request.args.get("url")
    if not url:
        return "Missing 'url' parameter", 400
    url = unquote(url)

    referer = request.args.get("referer", "https://playdesi.info/")
    headers = {**PROXY_HEADERS, "Referer": referer}

    try:
        upstream = requests.get(url, headers=headers, stream=True, timeout=30)
        upstream.raise_for_status()
    except Exception as exc:
        logger.error("Proxy error for %s: %s", url, exc)
        return f"Proxy error: {exc}", 502

    content_type = upstream.headers.get("Content-Type", "application/octet-stream")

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
    # Forward useful headers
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
    print("  On your iPhone: open Safari → http://<this-machine-ip>:{port}")
    print("  Then tap Share → Add to Home Screen for app-like experience\n")
    app.run(host="0.0.0.0", port=port, debug=debug)
