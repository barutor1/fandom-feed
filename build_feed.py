#!/usr/bin/env python3
"""Build one RSS feed from the newest uploads of every account in accounts.json.

Usage: python build_feed.py OUTPUT_DIR [--all] [--save-accounts]

OUTPUT_DIR holds state.json from the previous run and receives:
  feed.xml    the newest upload of every account, plus everything from the last KEEP_DAYS days
  latest.xml  only the newest LATEST_ITEMS uploads, for readers that reject large feeds
  state.json  what the next run starts from

--all            also check accounts that have been quiet for over a year (normally once a day)
--save-accounts  write each account's newest upload back to accounts.json
"""
import base64
import html
import json
import random
import re
import sys
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import requests

ON_TOPIC_ONLY = True  # False: include every upload, not just Undertale/Deltarune/FNaF ones
KEEP_DAYS = 3
LATEST_ITEMS = 1000
THREADS = {"youtube": 16, "soundcloud": 6, "spotify": 8}
GIVE_UP_AFTER = 40  # failures in a row before a platform is left alone until the next run
TIME_LIMIT = 5 * 60  # seconds; accounts not reached by then keep what the last run had

HERE = Path(__file__).parent
REPO_URL = "https://github.com/barutor1/fandom-feed"
RAW_URL = "https://raw.githubusercontent.com/barutor1/fandom-feed/feed"
NOW = datetime.now(timezone.utc)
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
started = time.monotonic()
failures = Counter()  # in a row, by platform
answers = Counter()  # by platform and HTTP status, 0 when there was none


class Unavailable(Exception):
    pass


def on_topic(text):
    return bool(TOPICS.search(unicodedata.normalize("NFKC", text or "")))


def get(platform, url, agent=DESKTOP):
    """Fetch a page, backing off on errors and giving up on a platform that keeps failing."""
    if not hasattr(local, "session"):
        local.session = requests.Session()
    for attempt in range(3):
        if failures[platform] >= GIVE_UP_AFTER or time.monotonic() - started > TIME_LIMIT:
            raise Unavailable("platform keeps failing, or time is up")
        try:
            r = local.session.get(url, headers={"User-Agent": agent, "Accept-Language": "en-US,en;q=0.9"}, timeout=20)
            status = r.status_code
        except requests.RequestException:
            status = 0
        answers[platform, status] += 1
        if status == 200:
            failures[platform] = 0
            r.encoding = "utf-8"
            return r
        if status == 404:
            break
        failures[platform] += 1
        time.sleep((5 if status in (403, 429) else 1) * (attempt + 1))
    raise Unavailable(url)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def youtube(account, known):
    root = ET.fromstring(get("youtube", f"https://www.youtube.com/feeds/videos.xml?channel_id={account['id']}").content)
    return [
        [
            e.findtext(ATOM + "title"),
            "https://www.youtube.com/watch?v=" + e.findtext(YT + "videoId"),
            iso(datetime.fromisoformat(e.findtext(ATOM + "published"))),
        ]
        for e in root.findall(ATOM + "entry")
    ]


def soundcloud(account, known):
    if account.get("rss"):
        url = f"https://feeds.soundcloud.com/users/soundcloud:users:{account['id']}/sounds.rss"
        root = ET.fromstring(get("soundcloud", url).content)
        return [
            [i.findtext("title"), i.findtext("link"), iso(parsedate_to_datetime(i.findtext("pubDate")))]
            for i in root.iter("item")
        ]
    # The uploader has not switched RSS on, so read the track list on their public page.
    page = " ".join(re.findall(r"<noscript>(.*?)</noscript>", get("soundcloud", account["url"]).text, re.S))
    return [
        [html.unescape(re.sub(r"<[^>]+>", "", title)).strip(), "https://soundcloud.com" + path, date.strip()]
        for path, title, date in SC_TRACK.findall(page)
    ]


def spotify(account, known):
    """Spotify has no RSS: read the public artist page, then the date of any release not seen before."""
    match = SPOTIFY_STATE.search(get("spotify", account["url"], MOBILE).text)
    if not match:
        raise Unavailable(account["url"])
    artist = json.loads(base64.b64decode(match.group(1)))["entities"]["items"]["spotify:artist:" + account["id"]]
    discography = artist.get("discography") or {}
    releases = [discography.get("latest") or {}]
    for kind in ("albums", "singles", "compilations"):
        for entry in (discography.get(kind) or {}).get("items") or []:
            releases += (entry.get("releases") or {}).get("items") or [entry]
    found = []
    for release in releases:
        name, uri, year = release.get("name"), release.get("uri") or "", (release.get("date") or {}).get("year") or 0
        if not name or uri.count(":") != 2 or not wanted(account, name):
            continue
        link = "https://open.spotify.com/" + "/".join(uri.split(":")[1:])
        dated = known.get(link)
        if dated:
            found.append([name, link, dated])
        elif year >= NOW.year - 1 and len(found) < 5:
            date = SPOTIFY_DATE.search(get("spotify", link, MOBILE).text)
            if date:
                found.append([name, link, date.group(1) + "T00:00:00Z"])
    return found


SOURCES = {"youtube": youtube, "soundcloud": soundcloud, "spotify": spotify}


def wanted(account, title):
    return not ON_TOPIC_ONLY or account["named"] or on_topic(title)


def key(account):
    return f"{account['platform']}:{account['id']}"


def is_due(account, items, check_all):
    """Accounts quiet for over a year are only checked in one of the day's eight runs."""
    quiet = not items or items[0][2] < iso(NOW - timedelta(days=365))
    return check_all or not quiet or zlib.crc32(account["id"].encode()) % 8 == NOW.hour // 3


def check(account, items):
    """Return the account's items brought up to date, or None if it could not be read."""
    try:
        fetched = SOURCES[account["platform"]](account, {i[1]: i[2] for i in items})
    except (Unavailable, ET.ParseError, ValueError, KeyError, TypeError, AttributeError):
        return None
    merged = {i[1]: i for i in items}
    for title, link, date in fetched:
        if date > iso(NOW + timedelta(days=1)):  # an uploader's typo, which would stay on top for years
            date = ""
        if title and link and wanted(account, title):
            merged[link] = [title, link, date]
    return trim(merged.values())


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
        f'<atom:link href="{RAW_URL}/{path.name}" rel="self" type="application/rss+xml"/>',
        f"<description>{text(description)}</description>",
        f"<lastBuildDate>{format_datetime(NOW)}</lastBuildDate>",
    ]
    for account, (title, link, date) in entries:
        labels = {"youtube": "YouTube", "soundcloud": "SoundCloud", "spotify": "Spotify"}
        categories = [labels[account["platform"]], *account["fandoms"]]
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
    state = {key(a): saved.get(key(a)) or ([a["newest"]] if a.get("newest") else []) for a in accounts}

    due = [a for a in accounts if is_due(a, state[key(a)], "--all" in sys.argv)]
    random.shuffle(due)  # so that a run cut short does not always miss the same accounts
    pools = {name: ThreadPoolExecutor(threads) for name, threads in THREADS.items()}
    checks = [(a, pools[a["platform"]].submit(check, a, state[key(a)])) for a in due]
    results = Counter()
    for account, future in checks:
        name, items = account["platform"], future.result()
        if items is None:  # keep what the last run had
            results[name, "failed"] += 1
            continue
        known = {i[1] for i in state[key(account)]}
        results[name, "checked"] += 1
        results[name, "new"] += sum(i[1] not in known for i in items)
        state[key(account)] = items
    for name in THREADS:
        print(name, {k: results[name, k] for k in ("checked", "failed", "new")}, end=" ")
        print("HTTP", {status: n for (platform, status), n in answers.items() if platform == name})
        if results[name, "failed"] > results[name, "checked"]:
            print(f"::warning::{name}: most accounts could not be read in this run")

    entries = [(a, tuple(i)) for a in accounts for i in state[key(a)]]
    entries.sort(key=lambda e: e[1][2], reverse=True)
    write_feed(out / "feed.xml", entries, f"Newest uploads from {len(accounts):,} Undertale, Deltarune and FNaF accounts")
    write_feed(out / "latest.xml", entries[:LATEST_ITEMS], f"The {LATEST_ITEMS:,} newest uploads")
    state_file.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(len(entries), "items from", len(accounts), "accounts, checked", len(due))

    if "--save-accounts" in sys.argv:
        rows = [json.dumps({**a, "newest": state[key(a)][0] if state[key(a)] else None}, ensure_ascii=False) for a in accounts]
        (HERE / "accounts.json").write_text("[\n" + ",\n".join(rows) + "\n]\n", encoding="utf-8")


if __name__ == "__main__":
    main()
