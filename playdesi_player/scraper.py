"""
Scraper for playdesi.info

Extracts video stream URLs (m3u8 / mp4) by:
1. Scraping the show/episode page for an embedded iframe
2. Following the iframe to the 3rd-party player page
3. Extracting the direct stream URL from the player page source

Supported embed hosts (extend as needed):
  - DoodStream  (dood.watch / doodstream.com)
  - Streamtape  (streamtape.com)
  - Voe.sx
  - Mixdrop     (mixdrop.co)
  - Generic HTML5 source tags
"""

import re
import time
import logging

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
    headers = {}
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
    from urllib.parse import urljoin
    return urljoin(base, href)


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
        title_tag = card.find(["h2", "h3", "h4", ".title", ".name"])
        title = title_tag.get_text(strip=True) if title_tag else a_tag.get_text(strip=True)
        img_tag = card.find("img")
        thumbnail = img_tag.get("src") or img_tag.get("data-src") if img_tag else None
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

    # DoodStream builds the URL as: pass_md5 path + token appended
    pass_md5 = re.search(r'/pass_md5/[^\'"]+', html)
    token = re.search(r"token=([a-z0-9]+)", html)
    if pass_md5 and token:
        md5_url = f"https://dood.watch{pass_md5.group()}"
        part_html = _get(md5_url, scraper=scraper, referer=embed_url)
        if part_html:
            ts = int(time.time() * 1000)
            stream_url = part_html.strip() + f"?token={token.group(1)}&expiry={ts}"
            return stream_url

    # Fallback: look for direct source tag
    m = re.search(r'file:\s*["\']([^"\']+\.(?:m3u8|mp4))["\']', html)
    if m:
        return m.group(1)
    return None


def _extract_streamtape(embed_url, scraper):
    """Extract mp4 URL from Streamtape embed."""
    html = _get(embed_url, scraper=scraper, referer="https://playdesi.info/")
    if not html:
        return None
    # Streamtape obfuscates URL across two JS vars — look for the pattern
    m = re.search(r'videolink\.innerHTML\s*=\s*"([^"]+)"', html)
    if m:
        return "https:" + m.group(1)
    m = re.search(r"get\s*\((['\"])(https?://[^'\"]+\.(?:m3u8|mp4)[^'\"]*)\1", html)
    if m:
        return m.group(2)
    return None


def _extract_voe(embed_url, scraper):
    """Extract m3u8 URL from Voe.sx embed."""
    html = _get(embed_url, scraper=scraper, referer="https://playdesi.info/")
    if not html:
        return None
    m = re.search(r"'hls':\s*'([^']+)'", html) or re.search(r'"hls":\s*"([^"]+)"', html)
    if m:
        return m.group(1)
    return None


def _extract_mixdrop(embed_url, scraper):
    """Extract stream URL from Mixdrop embed."""
    html = _get(embed_url, scraper=scraper, referer="https://playdesi.info/")
    if not html:
        return None
    m = re.search(r'MDCore\.wurl\s*=\s*"([^"]+)"', html)
    if m:
        url = m.group(1)
        return url if url.startswith("http") else "https:" + url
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
            return _abs_url(src, embed_url)

    # JS patterns
    patterns = [
        r'["\']?(https?://[^\s"\']+\.m3u8[^\s"\']*)["\']?',
        r'["\']?(https?://[^\s"\']+\.mp4[^\s"\']*)["\']?',
        r'file:\s*["\']([^"\']+\.(?:m3u8|mp4)[^"\']*)["\']',
        r'src:\s*["\']([^"\']+\.(?:m3u8|mp4)[^"\']*)["\']',
    ]
    for pattern in patterns:
        m = re.search(pattern, html)
        if m:
            return m.group(1)

    return None


# ------------------------------------------------------------------
# Main entry point
# ------------------------------------------------------------------

_EXTRACTORS = {
    "dood.watch": _extract_doodstream,
    "doodstream.com": _extract_doodstream,
    "dood.re": _extract_doodstream,
    "streamtape.com": _extract_streamtape,
    "streamtape.to": _extract_streamtape,
    "voe.sx": _extract_voe,
    "mixdrop.co": _extract_mixdrop,
    "mixdrop.to": _extract_mixdrop,
}


def get_stream_url(episode_url):
    """
    Given an episode page URL on playdesi.info, return a dict:
      {
        "stream_url": "<direct m3u8 or mp4 URL>",
        "title": "<episode title>",
        "embed_host": "<which host the video is on>",
        "error": None   # or error message string
      }
    """
    scraper = _make_scraper()
    html = _get(episode_url, scraper=scraper)
    if not html:
        return {"stream_url": None, "title": "", "embed_host": None,
                "error": "Could not fetch episode page"}

    soup = BeautifulSoup(html, "lxml")

    # Page title
    title_tag = soup.find("title")
    title = title_tag.get_text(strip=True) if title_tag else ""

    # Find embedded iframe
    iframe = soup.find("iframe", src=True)
    if not iframe:
        # Try data-src (lazy-loaded iframes)
        iframe = soup.find("iframe", attrs={"data-src": True})
        if iframe:
            iframe["src"] = iframe["data-src"]

    if not iframe:
        return {"stream_url": None, "title": title, "embed_host": None,
                "error": "No embedded video player found on page"}

    embed_url = _abs_url(iframe["src"], episode_url)
    logger.info("Embed URL: %s", embed_url)

    # Pick extractor by host
    from urllib.parse import urlparse
    host = urlparse(embed_url).netloc.lstrip("www.")
    extractor = _EXTRACTORS.get(host, _extract_generic)
    embed_host = host

    stream_url = extractor(embed_url, scraper)

    if not stream_url:
        return {
            "stream_url": None,
            "title": title,
            "embed_host": embed_host,
            "error": (
                f"Could not extract stream from {embed_host}. "
                "The embed host may need a new extractor — please open an issue."
            ),
        }

    return {"stream_url": stream_url, "title": title, "embed_host": embed_host, "error": None}
