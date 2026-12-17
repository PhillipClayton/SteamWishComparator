# Steam Wishlist Matcher

A small local Python tool that compares your **public Steam wishlist** with a game list exported from Apple Numbers.

It reports games on your Steam wishlist that also appear in the spreadsheet, regardless of which named store/platform the listed key supports. It does not list spreadsheet-only titles.

## Features

- Reads `.xlsx`, `.xlsm`, and `.csv` exports from Apple Numbers.
- Finds the `Game`, `Platform`, and optional `HB Choice Month` columns (column names are case-insensitive).
- Matches rows with any nonblank Platform/Store/Service value (for example Steam, Epic, GOG, or Amazon).
- Keeps blank-platform rows separate in an `Unknown Platform` report tab.
- Exact title matching plus fuzzy matching.
- Excludes obvious DLC, soundtrack, and extra-content rows by default.
- Includes Steam App ID, store link, matched spreadsheet title, platform, and Humble Choice month.
- Caches Steam app names locally to reduce repeat requests.
- Everything runs locally; no account password or Steam API key is requested.

## Requirements

- Python 3.10 or newer
- A public Steam wishlist
- A Numbers export saved as `.xlsx` or `.csv`

## Setup

### Linux (including Bazzite)

```bash
mkdir steam-wishlist-matcher
cd steam-wishlist-matcher
# Put steam_matcher.py and requirements.txt in this folder.
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### Windows

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
```

### macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Export from Numbers

In Numbers, use **File → Export To → Excel** (recommended) or **CSV**. Save the downloaded copy somewhere local.

The workbook should contain columns similar to:

| Game | Platform | HB Choice Month |
|---|---|---|
| Example Game | Steam | January 2024 |
| Another Game | GOG | February 2024 |

The first worksheet is used by default. If your data is on another worksheet, pass `--sheet "Sheet Name"`.

## Find your Steam profile ID

You can supply any of the following:

- 17-digit SteamID64
- `https://steamcommunity.com/profiles/7656119...`
- `https://steamcommunity.com/id/your-custom-name`

The wishlist must be public. The tool does not ask for your Steam password or log in to your account.

## Run

```bash
python steam_matcher.py --spreadsheet "/path/to/Unclaimed Games.xlsx" --steam-profile "76561198000000000"
```

Or use a profile URL:

```bash
python steam_matcher.py -f "./Unclaimed Games.xlsx" -s "https://steamcommunity.com/id/example/"
```

Output defaults to `steam_wishlist_matches.xlsx`. Choose another path with `--output`.

## Web interface

Run the local browser UI with:

```bash
python web_app.py
```

Open `http://127.0.0.1:8000` and enter a Steam username/profile URL/SteamID64. Upload an optional `.csv`, `.xlsx`, or `.xlsm` game list; without a list, the UI warns and asks before searching the full wishlist. Enable discovery to see external store searches, price-comparison searches, and legitimate free-game promotion pages for wishlist games not matched in the list. The wishlist must be public. The UI shows exact matches separately from fuzzy matches and lets you download the Excel report. Uploaded files are processed locally and limited to 25 MB; Steam profile and wishlist requests use Steam's public endpoints. Download reports expire when the app is restarted or after one hour.

## GitHub Pages

The browser UI can also be hosted as a static GitHub Pages site. It parses spreadsheets, matches game titles, and builds the Excel report in your browser. The spreadsheet is not uploaded. A small endpoint on your Render service fetches public Steam data because Steam may block cross-origin requests from browsers.

To deploy:

1. In the repository's **Settings → Pages**, select **GitHub Actions** as the build and deployment source. The included workflow publishes the `web/` directory on pushes to `master`.
2. Deploy this repository's Python app on your existing Render service with the start command `python web_app.py`. The server reads Render's `PORT` environment variable and listens on all interfaces.
3. Add a `PAGES_ORIGIN` environment variable to Render with the origin of your Pages site (for example, `https://phillipclayton.github.io`). Do not include the repository path or a trailing slash.
4. Set `window.STEAM_PROXY_URL` in `web/config.js` to your Render service's endpoint, such as `https://your-service.onrender.com/api/steam`, then commit and push the changes.

The Pages workflow handles website publishing, and Render handles Steam requests. The local Python web interface remains available; it does not require `PAGES_ORIGIN` when used locally.

## Matching behavior

- **Exact**: same title after normalizing capitalization, punctuation, accents, and whitespace.
- **Strong fuzzy**: similarity score at or above 90% by default.
- **Review**: score from 78% through 89% by default.
- Below 78%: omitted.

Rows with a named platform are eligible, including non-Steam key stores such as Amazon, Epic, and GOG. Rows with a blank platform remain separate and are not matched.

Change thresholds if needed:

```bash
python steam_matcher.py -f games.xlsx -s 76561198000000000 --threshold 92 --review-threshold 80
```

The fuzzy matcher is intentionally conservative. It does not automatically equate numbered sequels, different editions, or base games and DLC. The report shows the matched spreadsheet title so you can inspect fuzzy matches.

Obvious DLC/soundtrack/extra rows are excluded from matching by default. To include them:

```bash
python steam_matcher.py -f games.xlsx -s 76561198000000000 --include-extras
```

## Output workbook

- `Wishlist Matches`: exact, strong fuzzy, and review matches only.
- `Unknown Platform`: spreadsheet rows whose Platform cell is blank, for visibility. These rows are **not** used for matching.

Wishlist titles that do not match the spreadsheet are intentionally omitted.

## Notes and limitations

- Steam's wishlist endpoint is undocumented and may change.
- The wishlist needs to be public for this version.
- The tool uses Steam's public Store app-details endpoint to turn wishlist App IDs into names.
- A local cache at `~/.steam_wishlist_matcher_cache.json` stores app names between runs.
- If Steam changes its response format or blocks a request, the program prints an error rather than silently generating an incomplete report.
- This first version expects the spreadsheet headers to be on the first row.
