#!/usr/bin/env python3
"""Build one RSS feed from the newest uploads of every account in accounts.json.

Usage: python build_feed.py OUTPUT_DIR [--save-accounts]

OUTPUT_DIR holds state.json from the previous run and receives:
  feed.xml    the newest upload of every account, plus everything from the last KEEP_DAYS days
  latest.xml  only the newest LATEST_ITEMS uploads, for readers that reject large feeds
  state.json  what the next run starts from

--save-accounts  write each account's newest upload back to accounts.json
"""
import base64
import html
import json
import re
import sys
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from xml.sax.saxutils import escape

import requests

ON_TOPIC_ONLY = True  # False: include every upload, not just Undertale/Deltarune/FNaF ones
KEEP_DAYS = 3
LATEST_ITEMS = 1000
TIME_LIMIT = 5 * 60  # seconds; accounts not reached by then are first in line in the next run
ONCE_A_DAY = 21 * 3600  # seconds; a little under a day, because runs do not start on the dot

HERE = Path(__file__).parent
REPO_URL = "https://github.com/barutor1/fandom-feed"
FEED_URL = "https://raw.githubusercontent.com/barutor1/fandom-feed/feed"
NOW = datetime.now(timezone.utc)
STARTED = time.monotonic()
DESKTOP = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
MOBILE = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36"

TOPICS = re.compile(
    "|".join(
        [
            # Undertale
            r"under\s?tale", r"megalo\s?(?:vania|strike|laugh|machia|maniac)", r"toby ?fox", r"undyne", r"alphys",
            r"mettaton", r"asgore", r"\btoriel\b", r"\basriel\b", r"dreemurr", r"napstablook", r"\bgaster\b",
            r"death by glamou?r", r"spear of justice", r"bonetrousle", r"battle against a true hero",
            r"\b(?:papyrus|frisk|chara|vs\.?|fight) .{0,18}\bsans\b",
            r"\bsans(?:es)?\b.{0,25}\b(?:fight|papyrus|frisk|chara|skeleton|bad time|battle|genocide)",
            r"\b(?:ink|error|dust|killer|horror|nightmare|dream|cross|epic|fresh|geno|reaper|fell|swap|delta|color"
            r"|hardmode|insanity|blueberry|underswap|underfell|classic|ut|bad|lazy) ?sans\b",
            # Undertale AUs
            r"under(?:swap|fell|verse|novela)", r"\bx-?tale\b", r"swapfell", r"story\s?(?:shift|swap|spin)",
            r"(?:dust|horror|ink|error|glitch)\s?tale",
            r"(?:outer|reaper|farm|little|dance|after|echo|alter|killer|mafia|gaster)tale",
            r"dust(?:swap|belief)", r"flowerfell", r"handplates",
            # Deltarune
            r"delt(?:a|ra)\s?rune", r"\bralsei\b", r"\bspamton\b", r"\bjevil\b", r"\bkriselle\b", r"\bkralsei\b",
            r"\bsuselle\b", r"rouxls", r"rude buster", r"roaring knight", r"snowgrave",
            r"attack of the killer queen", r"the world revolving", r"deltatraveler", r"deltaswap",
            # Five Nights at Freddy's
            r"fnaf", r"\bfnas\b", r"five night'?s? (?:at|with|in)", r"at freddy'?s", r"freddy'?s (?:pizza|fnaf)",
            r"fazb", r"pizzaplex", r"scott cawthon", r"springtrap", r"glitchtrap", r"scrap ?trap", r"plushtrap",
            r"springbonnie", r"\bafton\b", r"fredbear", r"golden freddy", r"molten freddy", r"circus baby",
            r"\bballora\b", r"\bennard\b", r"\blolbit\b", r"funtime (?:freddy|foxy|chica)",
            r"glamrock (?:freddy|chica|bonnie|foxy|monty|roxy|mangle|endo)", r"roxanne wolf", r"montgomery gator",
            r"(?:withered|nightmare) (?:bonnie|freddy|chica|foxy|fredbear)", r"toy (?:bonnie|chica|freddy)",
            r"secret of the mimic", r"flumpty", r"\bpopgoes\b", r"\btjoc\b",
            # Other languages
            r"андерт[еэ]й?л", r"д[еэ]льт?а?\s?рун", r"фнаф", r"ночей с фредди", r"спрингтрап",
            r"アンダーテ[ーイ]ル", r"アンテ(?![ナィィロ])", r"デルタルー?ン", r"ファイブナイツ", r"メガロバニア",
            r"언더테일", r"델타룬", r"프레디의 피자", r"프나프", r"[传傳][说說]之下", r"三角符文", r"五夜[後后]宮?宫?",
            r"[أا]ندرتيل", r"فناف", r"อันเดอร์เทล", r"ฟนาฟ",
        ]
    ),
    re.I,
)
ATOM = "{http://www.w3.org/2005/Atom}"
YT = "{http://www.youtube.com/xml/schemas/2015}"
SC_TRACK = re.compile(
    r'<h2[^>]*itemprop="name"[^>]*><a[^>]*href="(/[^"]+)"[^>]*>(.*?)</a>.*?<time[^>]*>([^<]+)</time>', re.S
)
SPOTIFY_STATE = re.compile(r'<script id="initialState" type="text/plain">([^<]+)</script>')
SPOTIFY_DATE = re.compile(r'music:release_date"\s+content="(\d{4}-\d\d-\d\d)')

local = threading.local()
release_dates = {}  # Spotify release link -> date, kept between runs so each release is looked up once


class NotReached(Exception):
    """The site did not answer, or time ran out. The account is tried again in the next run."""


class Gone(Exception):
    """The account's page no longer exists."""


class Source:
    """One way of reading accounts, at its own pace so that no site is asked for too much at once."""

    def __init__(self, read, threads, per_second=None, per_run=None):
        self.read = read
        self.threads = threads
        self.gap = 1 / per_second if per_second else 0  # seconds between two requests
        self.per_run = per_run  # with a limit, each account is checked once a day at most
        self.lock = threading.Lock()
        self.next_start = 0.0
        self.failures = 0  # in a row
        self.answers = Counter()  # by HTTP status, 0 when there was none
        self.refused_at = None  # how many requests had been made at the first refusal
        self.finished = STARTED

    def get(self, url, agent=DESKTOP):
        """Fetch a page. An error slows the whole source down, and errors that keep coming stop it."""
        if not hasattr(local, "session"):
            local.session = requests.Session()
        for attempt in range(3):
            with self.lock:
                if self.failures >= 3 * self.threads or time.monotonic() - STARTED > TIME_LIMIT:
                    raise NotReached(url)
                start = max(time.monotonic(), self.next_start)
                self.next_start = start + self.gap
            time.sleep(max(0, start - time.monotonic()))
            try:
                r = local.session.get(url, headers={"User-Agent": agent, "Accept-Language": "en-US,en;q=0.9"}, timeout=20)
                status, retry_after = r.status_code, r.headers.get("Retry-After", "")
            except requests.RequestException:
                status, retry_after = 0, ""
            with self.lock:
                self.answers[status] += 1
                self.finished = time.monotonic()
                if status == 200:
                    self.failures = 0
                elif status != 404:
                    self.failures += 1
                    wait = 2 * (attempt + 1)
                    if status in (403, 429):
                        self.refused_at = self.refused_at or sum(self.answers.values())
                        wait = int(retry_after) if retry_after.isdigit() else 10 * (attempt + 1)
                    if wait > 60:  # asked to stay away for long: leave the site alone until the next run
                        self.failures = 3 * self.threads
                    self.next_start = max(self.next_start, time.monotonic() + wait)
            if status == 200:
                r.encoding = "utf-8"
                return r
            if status == 404:
                raise Gone(url)
        raise NotReached(url)


def on_topic(text):
    return bool(TOPICS.search(unicodedata.normalize("NFKC", text or "")))


def wanted(account, title):
    return not ON_TOPIC_ONLY or account.get("named") or on_topic(title)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def youtube(source, account):
    root = ET.fromstring(source.get(f"https://www.youtube.com/feeds/videos.xml?channel_id={account['id']}").content)
    return [
        [
            e.findtext(ATOM + "title"),
            "https://www.youtube.com/watch?v=" + e.findtext(YT + "videoId"),
            iso(datetime.fromisoformat(e.findtext(ATOM + "published"))),
        ]
        for e in root.findall(ATOM + "entry")
    ]


def soundcloud_feed(source, account):
    url = f"https://feeds.soundcloud.com/users/soundcloud:users:{account['id']}/sounds.rss"
    root = ET.fromstring(source.get(url).content)
    return [
        [i.findtext("title"), i.findtext("link"), iso(parsedate_to_datetime(i.findtext("pubDate")))]
        for i in root.iter("item")
    ]


def soundcloud_page(source, account):
    """For uploaders who have not switched RSS on: the track list on their public page."""
    page = " ".join(re.findall(r"<noscript>(.*?)</noscript>", source.get(account["url"]).text, re.S))
    tracks = [
        [html.unescape(re.sub(r"<[^>]+>", "", title)).strip(), "https://soundcloud.com" + path, date.strip()]
        for path, title, date in SC_TRACK.findall(page)
    ]
    if not tracks:
        raise ValueError("no tracks on the page")
    return tracks


def spotify(source, account):
    """Spotify has no RSS: read the public artist page, then the date of each release not seen before."""
    match = SPOTIFY_STATE.search(source.get(account["url"], MOBILE).text)
    if not match:
        raise ValueError("no artist data on the page")
    artist = json.loads(base64.b64decode(match.group(1)))["entities"]["items"]["spotify:artist:" + account["id"]]
    discography = artist.get("discography") or {}
    releases = [discography.get("latest") or {}]
    for kind in ("albums", "singles", "compilations"):
        for entry in (discography.get(kind) or {}).get("items") or []:
            releases += (entry.get("releases") or {}).get("items") or [entry]
    found, lookups = [], 0
    for release in releases:
        name, uri, year = release.get("name"), release.get("uri") or "", (release.get("date") or {}).get("year") or 0
        if not name or uri.count(":") != 2 or not wanted(account, name):
            continue
        link = "https://open.spotify.com/" + "/".join(uri.split(":")[1:])
        could_be_recent = year >= (NOW - timedelta(days=KEEP_DAYS)).year
        if link not in release_dates and (could_be_recent or not found) and lookups < 5:
            lookups += 1
            release_dates[link] = SPOTIFY_DATE.search(source.get(link, MOBILE).text).group(1) + "T00:00:00Z"
        if link in release_dates:
            found.append([name, link, release_dates[link]])
    return found


SOURCES = {
    "youtube": Source(youtube, threads=16),
    "soundcloud feeds": Source(soundcloud_feed, threads=6),
    # These two turn away a caller that asks for many pages at once, so they are read slowly, a part each run.
    "soundcloud pages": Source(soundcloud_page, threads=2, per_second=1, per_run=150),
    "spotify": Source(spotify, threads=2, per_second=1, per_run=160),
}


def source_name(account):
    if account["platform"] == "soundcloud":
        return "soundcloud feeds" if account.get("rss") else "soundcloud pages"
    return account["platform"]


def key(account):
    return f"{account['platform']}:{account['id']}"


def due(accounts, items, checked):
    """The accounts to check in this run, by source, starting with those that have waited longest.

    Accounts with nothing new for a year, and those of a source with a limit per run, are checked once a day.
    """
    year_ago = iso(NOW - timedelta(days=365))
    queues = {name: [] for name in SOURCES}
    for account in accounts:
        name, newest = source_name(account), items[key(account)][:1]
        daily = SOURCES[name].per_run or not newest or newest[0][2] < year_ago
        waited = NOW.timestamp() - checked[key(account)]
        if waited >= (ONCE_A_DAY if daily else 0):
            queues[name].append((waited, account))
    return {
        name: [account for _, account in sorted(queue, key=lambda q: -q[0])][: SOURCES[name].per_run]
        for name, queue in queues.items()
    }


def check(source, account, items):
    """Bring an account's items up to date. Says whether it was checked, unreadable or not reached."""
    try:
        fetched = source.read(source, account)
    except NotReached:
        return "not reached", items
    except (Gone, ET.ParseError, ValueError, KeyError, TypeError, AttributeError):
        return "unreadable", items
    merged = {i[1]: i for i in items}
    for title, link, date in fetched:
        if date > iso(NOW + timedelta(days=1)):  # an uploader's typo, which would stay on top for years
            date = ""
        if title and link and wanted(account, title):
            merged[link] = [title, link, date]
    return "checked", trim(merged.values())


def trim(items):
    items = sorted(items, key=lambda i: i[2], reverse=True)
    cutoff = iso(NOW - timedelta(days=KEEP_DAYS))
    return items[:1] + [i for i in items[1:] if i[2] >= cutoff]


def text(value):
    return escape(re.sub(r"[^\t\n\r\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]", "", value))


def write_feed(path, entries, description):
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" xmlns:dc="http://purl.org/dc/elements/1.1/">',
        "<channel>",
        "<title>Undertale, Deltarune &amp; FNaF</title>",
        f"<link>{REPO_URL}</link>",
        f'<atom:link href="{FEED_URL}/{path.name}" rel="self" type="application/rss+xml"/>',
        f"<description>{text(description)}</description>",
        f"<lastBuildDate>{format_datetime(NOW)}</lastBuildDate>",
    ]
    for account, (title, link, date) in entries:
        labels = {"youtube": "YouTube", "soundcloud": "SoundCloud", "spotify": "Spotify"}
        categories = [labels[account["platform"]], *account.get("fandoms", [])]
        lines.append(
            f"<item><title>{text(title)}</title><link>{text(link)}</link>"
            f'<guid isPermaLink="false">{text(key(account) + ":" + link)}</guid>'
            f"<dc:creator>{text(account['name'])}</dc:creator>"
            + (f"<pubDate>{format_datetime(datetime.fromisoformat(date))}</pubDate>" if date else "")
            + "".join(f"<category>{c}</category>" for c in categories)
            + "</item>"
        )
    path.write_text("\n".join([*lines, "</channel>", "</rss>", ""]), encoding="utf-8")


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    accounts = json.loads((HERE / "accounts.json").read_text(encoding="utf-8"))
    state_file = out / "state.json"
    saved = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    if set(saved) != {"checked", "items", "release_dates"}:  # there is none yet, or an older version wrote it
        saved = {"checked": {}, "items": {}, "release_dates": {}}
    items = {key(a): saved["items"].get(key(a)) or ([a["newest"]] if a.get("newest") else []) for a in accounts}
    checked = {key(a): saved["checked"].get(key(a), 0) for a in accounts}
    release_dates.update(saved["release_dates"])
    for account in accounts:
        if account["platform"] == "spotify":
            release_dates.update({link: date for _, link, date in items[key(account)] if date})

    queues = due(accounts, items, checked)
    pools = {name: ThreadPoolExecutor(source.threads) for name, source in SOURCES.items()}
    checks = [
        (name, account, pools[name].submit(check, SOURCES[name], account, items[key(account)]))
        for name, queue in queues.items()
        for account in queue
    ]
    tally = Counter()
    for name, account, future in checks:
        outcome, fresh = future.result()
        tally[name, outcome] += 1
        tally[name, "new"] += len({i[1] for i in fresh} - {i[1] for i in items[key(account)]})
        items[key(account)] = fresh
        if outcome != "not reached":
            checked[key(account)] = int(NOW.timestamp())
    for name, source in SOURCES.items():
        counts = ", ".join(f"{tally[name, k]:,} {k}" for k in ("checked", "unreadable", "not reached", "new"))
        refused = f", first refused at request {source.refused_at}" if source.refused_at else ""
        print(f"{name}: {counts} in {source.finished - STARTED:.0f} s; HTTP {dict(source.answers)}{refused}")
        if tally[name, "not reached"] > len(queues[name]) / 2:
            print(f"::warning::{name}: the site turned most requests away in this run")
        if tally[name, "unreadable"] > len(queues[name]) / 2:
            print(f"::warning::{name}: most accounts could not be read, so its pages may have changed")

    entries = [(a, tuple(i)) for a in accounts for i in items[key(a)]]
    entries.sort(key=lambda e: e[1][2], reverse=True)
    write_feed(out / "feed.xml", entries, f"Newest uploads from {len(accounts):,} Undertale, Deltarune and FNaF accounts")
    write_feed(out / "latest.xml", entries[:LATEST_ITEMS], f"The {LATEST_ITEMS:,} newest uploads")
    state = {"checked": checked, "items": items, "release_dates": release_dates}
    state_file.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{len(entries):,} items from {len(accounts):,} accounts")

    if "--save-accounts" in sys.argv:
        rows = [json.dumps({**a, "newest": items[key(a)][0] if items[key(a)] else None}, ensure_ascii=False) for a in accounts]
        (HERE / "accounts.json").write_text("[\n" + ",\n".join(rows) + "\n]\n", encoding="utf-8")


if __name__ == "__main__":
    main()
