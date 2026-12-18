<div align="right">

**English** · [简体中文](README.zh-CN.md)

</div>

# Soundtrack · 声轨

A modern web-based music **search / download / player** built on top of [musicdl](https://github.com/CharlesPikachu/musicdl).
Supports NetEase Cloud Music, Kuwo, QQ Music, and Migu. **Only Migu is enabled by default** — the rest are one click away in the UI.

## Why it doesn't freeze

musicdl's search is slow because it resolves the **real audio URL for every single result** (multiple network round-trips). A naive blocking `music_client.search()` makes the UI hang for 10–30 seconds. This project avoids that with a few techniques:

- **Per-result streaming.** The backend drives musicdl's `_search` directly, watches the result list it fills in as it resolves each track, and pushes every track to the browser the instant it's ready via Server-Sent Events (SSE). Results appear one by one instead of all at once after a long wait.
- **Concurrent sources.** Each music source runs on its own thread, so fast sources (Migu) show up first and slow ones never block them.
- **Watchdog timeout.** Any source that hangs longer than `PER_SOURCE_TIMEOUT` seconds is dropped and flagged, so one stuck platform can never freeze the whole UI.
- **Instant playback.** The direct URL is already resolved during search, so playback streams through a backend proxy (with HTTP Range support for seeking) — no need to download the full track first.
- **Live download progress.** Chunked downloads report downloaded MB and speed in real time.
- **Automatic tag completion.** After downloading, missing title / artist / album / cover / lyrics are filled from the search result for common formats (MP3, FLAC, OGG/Opus, M4A, WAV, AIFF, WMA, APEv2); existing tags are never overwritten.

## Run

On Windows, double-click `start.bat` (or run it from a terminal). It sets UTF-8, installs missing dependencies, and starts the server.

Or run manually:

```bash
pip install -r requirements.txt
python app.py
# open http://127.0.0.1:5000 in your browser
```

Use `PORT=8080 python app.py` to pick a different port. Downloaded files are saved under `downloads/<source>/`.

> ⚠️ You need a network environment that can reach the music platforms. For learning and research only — please respect copyright and each platform's terms of service.

## Usage

- Type a keyword in the top bar to search; results stream in one by one.
- Toggle music sources with the chips at the top (only Migu is on by default).
- Each row: ▷ play, ⭳ download. Double-clicking a row also plays it.
- Bottom player bar: previous / play-pause / next, seek, volume, live spectrum.
- The "词" button opens the synced lyrics panel; the button in the bottom-right opens the downloads list.
- Shortcuts: `Space` to play/pause, `Alt+←/→` for previous/next track.

## Structure

```
app.py             Flask backend: streaming search (SSE) / audio proxy (Range) / cover proxy / download progress (SSE)
tagging.py         Metadata writer (mutagen): fills missing title/artist/album/cover/lyrics
start.bat          Windows one-click local launcher
static/index.html  UI markup
static/style.css   Visual styling (dark "recording-studio" theme)
static/app.js      Frontend logic: streaming render / Web Audio spectrum / synced lyrics / downloads
```

## Configuration

Constants at the top of `app.py`:

- `SUPPORTED_SOURCES` — add or remove music sources, change which are on by default.
- `SEARCH_SIZE_PER_SOURCE` — how many tracks to resolve per source (larger = slower).
- `SEARCH_PAGE_SIZE` — tracks per search page. musicdl resolves results within a page sequentially, so a smaller page creates more page threads and resolves more tracks concurrently; total concurrency per source is `ceil(SEARCH_SIZE_PER_SOURCE / SEARCH_PAGE_SIZE)`.
- `CLIENT_THREADINGS` — per-source concurrency limit (default: Netease 8, QQ 4; other sources fall back to 5). It is passed to `musicdl.MusicClient(clients_threadings=...)` and also enforced on the streaming search path, so a source never runs more page threads than its limit; effective concurrency is `min(CLIENT_THREADINGS[source], ceil(SEARCH_SIZE_PER_SOURCE / SEARCH_PAGE_SIZE))`.
- `PER_SOURCE_TIMEOUT` — per-source timeout in seconds.

For member-quality audio, pass `default_search_cookies` to the relevant source inside `ClientManager._build()`, following the official musicdl docs.

## Credits

Built on [CharlesPikachu/musicdl](https://github.com/CharlesPikachu/musicdl). All search and audio-resolution logic comes from musicdl; this project adds the streaming web UI, player, and download experience.
