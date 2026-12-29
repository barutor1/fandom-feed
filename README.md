# fandom-feed

One RSS feed for 10,000 Undertale, Deltarune and FNaF accounts on YouTube, SoundCloud and Spotify.

| Feed | What's in it |
|---|---|
| [feed.xml](https://raw.githubusercontent.com/barutor1/fandom-feed/feed/feed.xml) | The newest upload of every account, plus everything from the last 3 days |
| [latest.xml](https://raw.githubusercontent.com/barutor1/fandom-feed/feed/latest.xml) | Only the 1,000 newest uploads, for readers that reject large feeds |

Accounts named after the games have all their uploads included. For the rest, only uploads whose titles mention the games are. Set `ON_TOPIC_ONLY = False` in `build_feed.py` to include everything.

## How often it updates

A run starts every 3 hours. To start one right away, use **Actions → Update feed → Run workflow**.

- YouTube channels and SoundCloud accounts with RSS are checked in every run.
- Spotify has no RSS, and some SoundCloud users leave theirs off. Their public pages are read instead, slowly, so each of these accounts is checked about once a day.
- Accounts with nothing new for a year are also checked once a day.

## Files

- `accounts.json` is the account list, one account a line. Add or remove a line to change what the feed follows. A line needs `platform`, `id`, `name` and `url`; `id` is the YouTube channel ID, the SoundCloud user number or the Spotify artist ID. `"named": true` includes all of an account's uploads. `newest` is filled in once a month.
- `build_feed.py` checks the accounts and writes the feeds.
- `.github/workflows/update.yml` runs it and publishes the result to the `feed` branch.
