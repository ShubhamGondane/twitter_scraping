"""
Scraper for playdesi.info

Extracts ALL video stream URLs (m3u8 / mp4) per episode by:
1. Scraping the episode page for ALL embedded iframes (Server 1, Server 2, …)
2. Following each iframe to the 3rd-party player page
3. Extracting the direct stream URL from each player

Supported embed hosts (extend _EXTRACTORS as needed):
  - DoodStream  (dood.watch / doodstream.com / dood.re)
  - Streamtape  (streamtape.com / streamtape.to)
  - Voe.sx
  - Mixdrop     (mixdrop.co / mixdrop.to)
  - Generic HTML5 source tags (fallback)
"""

import re
import time
import logging
from urllib.parse import urljoin, urlparse

import cloudscraper
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

BASE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

# ------------------------------------------------------------------
# Low-level helpers
# ------------------------------------------------------------------

def _make_scraper():
    """Create a cloudscraper session that bypasses Cloudflare JS challenges."""
    scraper = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "mobile": False}
    )
    scraper.headers.update(BASE_HEADERS)
    return scraper


def _get(url, scraper=None, referer=None, timeout=20):
    """Fetch a URL and return the response text, or None on failure."""
    if scraper is None:
        scraper = _make_scraper()
    # Always include BASE_HEADERS; overlay referer if provided
    headers = dict(BASE_HEADERS)
    if referer:
        headers["Referer"] = referer
    try:
        resp = scraper.get(url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        return resp.text
    except Exception as exc:
        logger.warning("GET %s failed: %s", url, exc)
        return None


def _abs_url(href, base):
    """Make a relative href absolute using base URL."""
    if not href:
        return None
    if href.startswith("http"):
        return href
    return urljoin(base, href)


def _ensure_https(url):
    """Normalise protocol-relative (//…) URLs to https."""
    if url and url.startswith("//"):
        return "https:" + url
    return url


# ------------------------------------------------------------------
# Site scraping — show / episode listing
# ------------------------------------------------------------------

def get_shows(page_url="https://playdesi.info/"):
    """
    Scrape the main page (or a category page) and return a list of show dicts:
      [{"title": "...", "url": "...", "thumbnail": "..."}]
    """
    scraper = _make_scraper()
    html = _get(page_url, scraper=scraper)
    if not html:
        return []

    soup = BeautifulSoup(html, "lxml")
    shows = []

    # Common patterns: article cards, .post, .item, .movie-item
    cards = (
        soup.select("article.item")
        or soup.select(".post")
        or soup.select(".movie-item")
        or soup.select("article")
    )

    for card in cards:
        a_tag = card.find("a", href=True)
        if not a_tag:
            continue
        # Try heading tags first, then common class patterns
        title_tag = (
            card.find(["h2", "h3", "h4"])
            or card.select_one("[class*='title'], [class*='name']")
        )
        title = title_tag.get_text(strip=True) if title_tag else a_tag.get_text(strip=True)
        img_tag = card.find("img")
        thumbnail = None
        if img_tag:
            thumbnail = img_tag.get("src") or img_tag.get("data-src")
        url = _abs_url(a_tag["href"], page_url)
        if url and title:
            shows.append({"title": title, "url": url, "thumbnail": thumbnail})

    return shows


def get_episodes(show_url):
    """
    Scrape a show/series page and return a list of episode dicts:
      [{"title": "...", "url": "..."}]
    """
    scraper = _make_scraper()
    html = _get(show_url, scraper=scraper)
    if not html:
        return []

    soup = BeautifulSoup(html, "lxml")
    episodes = []

    # Look for episode links — usually in a list or episode grid
    ep_links = (
        soup.select(".episodes-list a")
        or soup.select(".episode-item a")
        or soup.select(".episodios li a")
        or soup.select(".ep_links a")
        or soup.select("a[href*='episode']")
        or soup.select("a[href*='ep-']")
    )

    seen = set()
    for a in ep_links:
        url = _abs_url(a.get("href"), show_url)
        if not url or url in seen:
            continue
        seen.add(url)
        title = a.get_text(strip=True) or a.get("title") or url
        episodes.append({"title": title, "url": url})

    return episodes


# ------------------------------------------------------------------
# Stream URL extraction — per embed host
# ------------------------------------------------------------------

def _extract_doodstream(embed_url, scraper):
    """Extract m3u8/mp4 URL from DoodStream embed."""
    html = _get(embed_url, scraper=scraper, referer="https://playdesi.info/")
    if not html:
        return None

    # DoodStream URL = base from /pass_md5/ endpoint + ?token=<tok>&expiry=<future_ts>
    pass_md5 = re.search(r'/pass_md5/[^\'"&\s]+', html)
    token = re.search(r"token=([a-zA-Z0-9_-]+)", html)
    if pass_md5 and token:
        # Use same domain as embed_url (dood.watch vs dood.re vs doodstream.com)
        domain = urlparse(embed_url).netloc
        md5_url = f"https://{domain}{pass_md5.group()}"
        part_html = _get(md5_url, scraper=scraper, referer=embed_url)
        if part_html:
            # expiry should be a FUTURE timestamp (1 hour from now), in milliseconds
            expiry = int((time.time() + 3600) * 1000)
            stream_url = part_html.strip() + f"?token={token.group(1)}&expiry={expiry}"
            return stream_url

    # Fallback: look for direct source URL in JS
    m = re.search(r'''(?:file|src):\s*['"]([^'"]+\.(?:m3u8|mp4)[^'"]*)['"]''', html)
    if m:
        return _ensure_https(m.group(1))
    return None


def _extract_streamtape(embed_url, scraper):
    """Extract mp4 URL from Streamtape embed."""
    html = _get(embed_url, scraper=scraper, referer="https://playdesi.info/")
    if not html:
        return None

    # Streamtape builds URL via JS string concatenation:
    # document.getElementById('ideoooolink').innerHTML = "//streamtape.com/get_video?id=...";
    m = (
        re.search(r"videolink\.innerHTML\s*=\s*['\"]([^'\"]+)['\"]", html)
        or re.search(r"getElementById\(['\"]ideoooolink['\"]\)\.innerHTML\s*=\s*['\"]([^'\"]+)['\"]", html)
    )
    if m:
        url = m.group(1)
        return _ensure_https(url) if not url.startswith("http") else url

    # Secondary fallback
    m = re.search(r"(https?://streamtape\.[a-z]+/get_video[^\s'\"]+)", html)
    if m:
        return m.group(1)
    return None


def _extract_voe(embed_url, scraper):
    """Extract m3u8 URL from Voe.sx embed."""
    html = _get(embed_url, scraper=scraper, referer="https://playdesi.info/")
    if not html:
        return None

    m = re.search(r"""['"]hls['"]\s*:\s*['"](.+?)['"]""", html)
    if m:
        return _ensure_https(m.group(1))

    # Fallback: look for any m3u8 in JS
    m = re.search(r"(https?://[^\s'\"]+\.m3u8(?:\?[^\s'\"]*)?)", html)
    if m:
        return m.group(1)
    return None


def _extract_mixdrop(embed_url, scraper):
    """Extract stream URL from Mixdrop embed."""
    html = _get(embed_url, scraper=scraper, referer="https://playdesi.info/")
    if not html:
        return None

    m = re.search(r'MDCore\.wurl\s*=\s*["\']([^"\']+)["\']', html)
    if m:
        return _ensure_https(m.group(1))
    return None


def _extract_generic(embed_url, scraper):
    """Generic extractor: look for m3u8/mp4 sources in HTML or JS."""
    html = _get(embed_url, scraper=scraper, referer="https://playdesi.info/")
    if not html:
        return None

    soup = BeautifulSoup(html, "lxml")

    # HTML5 <source> or <video src>
    for tag in soup.find_all(["source", "video"]):
        src = tag.get("src") or tag.get("data-src")
        if src and re.search(r'\.(m3u8|mp4)', src):
            return _ensure_https(_abs_url(src, embed_url))

    # JS patterns — anchored to require at least a quoted context
    patterns = [
        r"""['"]?(https?://[^'"\s]+\.m3u8(?:\?[^'"\s]*)?)['"]?""",
        r"""['"]?(https?://[^'"\s]+\.mp4(?:\?[^'"\s]*)?)['"]?""",
        r"""(?:file|src)\s*:\s*['"]([^'"]+\.(?:m3u8|mp4)[^'"]*)['"]""",
    ]
    for pattern in patterns:
        m = re.search(pattern, html)
        if m:
            return _ensure_https(m.group(1))

    return None


# ------------------------------------------------------------------
# Host → extractor map
# ------------------------------------------------------------------

_EXTRACTORS = {
    "dood.watch": _extract_doodstream,
    "doodstream.com": _extract_doodstream,
    "dood.re": _extract_doodstream,
    "dood.la": _extract_doodstream,
    "streamtape.com": _extract_streamtape,
    "streamtape.to": _extract_streamtape,
    "voe.sx": _extract_voe,
    "mixdrop.co": _extract_mixdrop,
    "mixdrop.to": _extract_mixdrop,
}


# ------------------------------------------------------------------
# Main entry point — returns ALL streams found on the episode page
# ------------------------------------------------------------------

def get_stream_urls(episode_url):
    """
    Given an episode page URL on playdesi.info, return a dict:
      {
        "streams": [
          {"label": "Server 1", "stream_url": "...", "embed_host": "dood.watch"},
          {"label": "Server 2", "stream_url": "...", "embed_host": "streamtape.com"},
          ...
        ],
        "title": "<episode title>",
        "error": None   # or error message string if ALL extractions fail
      }

    Iframes are processed in order — Server 1 = first iframe found, etc.
    Failed extractions are silently skipped (they don't block successful ones).
    """
    scraper = _make_scraper()
    html = _get(episode_url, scraper=scraper)
    if not html:
        return {"streams": [], "title": "", "error": "Could not fetch episode page"}

    soup = BeautifulSoup(html, "lxml")

    # Page title
    title_tag = soup.find("title")
    title = title_tag.get_text(strip=True) if title_tag else ""

    # Collect ALL iframes (standard src or lazy data-src)
    raw_iframes = []
    for iframe in soup.find_all("iframe"):
        src = iframe.get("src") or iframe.get("data-src")
        if src:
            raw_iframes.append(src)

    if not raw_iframes:
        return {"streams": [], "title": title, "error": "No embedded video player found on page"}

    streams = []
    for idx, src in enumerate(raw_iframes):
        embed_url = _abs_url(src, episode_url)
        if not embed_url:
            continue

        host = urlparse(embed_url).netloc.lstrip("www.")
        extractor = _EXTRACTORS.get(host, _extract_generic)
        logger.info("Server %d: trying %s via %s extractor", idx + 1, embed_url, host)

        try:
            stream_url = extractor(embed_url, scraper)
        except Exception as exc:
            logger.warning("Extractor failed for %s: %s", embed_url, exc)
            stream_url = None

        if stream_url:
            streams.append({
                "label": f"Server {idx + 1}",
                "stream_url": stream_url,
                "embed_host": host,
            })
        else:
            logger.warning("Server %d (%s): could not extract stream", idx + 1, host)

    if not streams:
        return {
            "streams": [],
            "title": title,
            "error": (
                "Could not extract any stream from this episode. "
                "The embed hosts may have changed — try a different episode or open an issue."
            ),
        }

    return {"streams": streams, "title": title, "error": None}


# ------------------------------------------------------------------
# Legacy single-stream shim (kept for backwards compat with tests)
# ------------------------------------------------------------------

def get_stream_url(episode_url):
    """Returns the first successfully extracted stream (legacy API)."""
    result = get_stream_urls(episode_url)
    if result["streams"]:
        first = result["streams"][0]
        return {
            "stream_url": first["stream_url"],
            "title": result["title"],
            "embed_host": first["embed_host"],
            "error": None,
        }
    return {"stream_url": None, "title": result["title"], "embed_host": None, "error": result["error"]}
