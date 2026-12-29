# fandom-feed

One RSS feed for 10,000 Undertale, Deltarune and FNaF accounts on YouTube, SoundCloud and Spotify. It updates every 3 hours.

| Feed | What's in it |
|---|---|
| [feed.xml](https://raw.githubusercontent.com/barutor1/fandom-feed/feed/feed.xml) | The newest upload of every account, plus everything from the last 3 days |
| [latest.xml](https://raw.githubusercontent.com/barutor1/fandom-feed/feed/latest.xml) | Only the 1,000 newest uploads, for readers that reject large feeds |

Accounts named after the games have all their uploads included. For the rest, only uploads whose titles mention the games are. Set `ON_TOPIC_ONLY = False` in `build_feed.py` to include everything.

## How it works

- `accounts.json` is the account list. Add or remove a line to change what the feed follows.
- `build_feed.py` reads each account's RSS feed. Spotify has none, and some SoundCloud users leave theirs off, so it reads their public pages instead.
- `.github/workflows/update.yml` runs it and publishes the result to the `feed` branch. To update right away, use **Actions → Update feed → Run workflow**.
- Accounts that have been quiet for over a year are checked once a day.
