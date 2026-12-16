#!/usr/bin/env python3
"""Compare a public Steam wishlist against a locally downloaded game spreadsheet."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
import defusedxml.ElementTree as ET
from defusedxml.common import DefusedXmlException
from rapidfuzz import fuzz, process

STEAM_WISHLIST_URL = "https://api.steampowered.com/IWishlistService/GetWishlist/v1/"
STEAM_APPDETAILS_URL = "https://store.steampowered.com/api/appdetails"
STEAM_RESOLVE_URL = "https://steamcommunity.com/id/{vanity}/?xml=1"
USER_AGENT = "SteamWishlistSpreadsheetMatcher/0.1"


@dataclass
class SheetGame:
    title: str
    platform: str = ""
    month: str = ""
    row_number: int = 0


@dataclass
class Match:
    steam_title: str
    appid: int
    sheet_title: str
    platform: str
    month: str
    score: int
    match_type: str


def normalize_title(value: str) -> str:
    """Normalize punctuation, accents, case, and common edition separators."""
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.casefold().replace("&", " and ")
    value = re.sub(r"[\u2010-\u2015]", "-", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def is_steam_platform(platform: str) -> bool:
    p = normalize_title(platform)
    # Steam VR is still a Steam entitlement; Steam/EGS explicitly includes Steam.
    return "steam" in p


def is_probable_dlc_or_extras(title: str) -> bool:
    """Conservative exclusion of obvious add-ons; base-game titles remain eligible."""
    t = normalize_title(title)
    markers = (
        " dlc", " soundtrack", " artbook", " season pass", " expansion pass",
        " costume pack", " resource pack", " currency", " bonus content",
        " digital extras", " upgrade pack", " supporter pack",
    )
    return any(marker in f" {t}" for marker in markers)


def load_spreadsheet(path: Path, sheet_name: str | None = None) -> tuple[list[SheetGame], list[SheetGame]]:
    """Return (eligible Steam rows, rows with blank/unknown platform)."""
    suffix = path.suffix.lower()
    rows: list[dict[str, Any]] = []

    if suffix == ".csv":
        # utf-8-sig handles Numbers/Excel CSV exports with a BOM.
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            sample = f.read(4096)
            f.seek(0)
            try:
                dialect = csv.Sniffer().sniff(sample)
            except csv.Error:
                dialect = csv.excel
            rows = list(csv.DictReader(f, dialect=dialect))
    elif suffix in (".xlsx", ".xlsm"):
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise RuntimeError("Install openpyxl to read Excel files: pip install openpyxl") from exc
        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb[sheet_name] if sheet_name else wb.active
        values = ws.iter_rows(values_only=True)
        headers = next(values, None)
        if not headers:
            raise ValueError("The selected worksheet is empty.")
        headers = [str(h or "").strip() for h in headers]
        for values_row in values:
            rows.append({headers[i]: values_row[i] if i < len(values_row) else "" for i in range(len(headers))})
    else:
        raise ValueError("Please provide a .xlsx, .xlsm, or .csv file exported from Numbers.")

    if not rows:
        raise ValueError("No data rows were found in the spreadsheet.")

    def find_column(names: list[str], required: bool = False) -> str | None:
        mapping = {normalize_title(k): k for k in rows[0].keys()}
        for name in names:
            if normalize_title(name) in mapping:
                return mapping[normalize_title(name)]
        if required:
            raise ValueError(f"Could not find a column named {names[0]!r}. Found: {list(rows[0].keys())}")
        return None

    title_col = find_column(["Game", "Title", "Name"], required=True)
    platform_col = find_column(["Platform", "Store", "Service"])
    month_col = find_column(["HB Choice Month", "Humble Choice Month", "Bundle Month", "Month"])

    eligible: list[SheetGame] = []
    unknown: list[SheetGame] = []
    for row_num, row in enumerate(rows, start=2):
        title = str(row.get(title_col) or "").strip()
        if not title:
            continue
        platform = str(row.get(platform_col) or "").strip() if platform_col else ""
        month = str(row.get(month_col) or "").strip() if month_col else ""
        item = SheetGame(title, platform, month, row_num)
        if not platform:
            unknown.append(item)
        elif is_steam_platform(platform):
            eligible.append(item)
    return eligible, unknown


def resolve_steam_id(profile_input: str, session: requests.Session) -> str:
    """Accept SteamID64, a /profiles/ URL, or a custom /id/ URL."""
    value = profile_input.strip()
    if re.fullmatch(r"\d{17}", value):
        return value

    if "://" not in value and ("/" in value or "." in value):
        value = "https://" + value
    parsed = urlparse(value)
    parts = [p for p in parsed.path.split("/") if p]

    if len(parts) >= 2 and parts[0].lower() == "profiles" and re.fullmatch(r"\d{17}", parts[1]):
        return parts[1]
    if len(parts) >= 2 and parts[0].lower() == "id":
        vanity = parts[1]
    elif len(parts) == 1 and not re.fullmatch(r"\d+", parts[0]):
        vanity = parts[0]
    else:
        raise ValueError("Enter a 17-digit SteamID64 or a Steam profile URL.")

    response = session.get(STEAM_RESOLVE_URL.format(vanity=vanity), timeout=25)
    response.raise_for_status()
    try:
        root = ET.fromstring(response.text)
        steam_id = root.findtext("steamID64")
    except (ET.ParseError, DefusedXmlException):
        steam_id = None
    if not steam_id or not re.fullmatch(r"\d{17}", steam_id.strip()):
        raise ValueError("Could not resolve that custom profile URL. Try using your 17-digit SteamID64.")
    return steam_id.strip()


def fetch_wishlist(steam_id: str, session: requests.Session) -> list[int]:
    response = session.get(STEAM_WISHLIST_URL, params={"steamid": steam_id}, timeout=30)
    response.raise_for_status()
    payload = response.json()
    items = payload.get("response", {}).get("items")
    if items is None:
        raise RuntimeError(
            "Steam did not return wishlist items. The wishlist may be private, empty, "
            "or Steam may have changed its endpoint."
        )
    appids = []
    for item in items:
        try:
            appids.append(int(item["appid"]))
        except (KeyError, TypeError, ValueError):
            continue
    if not appids:
        raise RuntimeError("Steam returned no wishlist app IDs. Check that the wishlist is public and not empty.")
    return list(dict.fromkeys(appids))


def fetch_app_names(appids: list[int], session: requests.Session, cache_path: Path) -> dict[int, str]:
    cache: dict[str, str] = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            cache = {}

    result: dict[int, str] = {}
    missing = []
    for appid in appids:
        cached = cache.get(str(appid))
        if cached:
            result[appid] = cached
        else:
            missing.append(appid)

    # Keep batches modest; fall back to individual lookups if Steam rejects a batch.
    for start in range(0, len(missing), 50):
        batch = missing[start:start + 50]
        response = session.get(
            STEAM_APPDETAILS_URL,
            params={"appids": ",".join(map(str, batch)), "l": "english"},
            timeout=45,
        )
        if response.status_code == 400 and len(batch) > 1:
            for appid in batch:
                response = session.get(
                    STEAM_APPDETAILS_URL,
                    params={"appids": str(appid), "l": "english"},
                    timeout=45,
                )
                response.raise_for_status()
                entry = response.json().get(str(appid), {})
                name = entry.get("data", {}).get("name") if entry.get("success") else None
                if name:
                    result[appid] = name
                    cache[str(appid)] = name
                time.sleep(0.25)
            continue
        response.raise_for_status()
        data = response.json()
        for appid in batch:
            entry = data.get(str(appid), {})
            name = entry.get("data", {}).get("name") if entry.get("success") else None
            if name:
                result[appid] = name
                cache[str(appid)] = name
        # Be polite to the Store endpoint.
        if start + 50 < len(missing):
            time.sleep(0.25)

    cache_path.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
    return result


def best_match(steam_title: str, sheet_games: list[SheetGame], threshold: int, review_threshold: int) -> Match | None:
    # Match only the eligible Steam rows, not unknown-platform or non-Steam rows.
    candidates: dict[str, SheetGame] = {}
    for item in sheet_games:
        if is_probable_dlc_or_extras(item.title):
            continue
        key = normalize_title(item.title)
        if key and key not in candidates:
            candidates[key] = item

    query = normalize_title(steam_title)
    if not query or not candidates:
        return None

    exact = candidates.get(query)
    if exact:
        return Match(steam_title, 0, exact.title, exact.platform, exact.month, 100, "Exact")

    # WRatio handles word order and partial subtitles more robustly than plain ratio.
    choice = process.extractOne(query, list(candidates.keys()), scorer=fuzz.WRatio)
    if not choice:
        return None
    matched_key, score, _ = choice
    item = candidates[matched_key]
    if score >= threshold:
        kind = "Strong fuzzy"
    elif score >= review_threshold:
        kind = "Review"
    else:
        return None
    return Match(steam_title, 0, item.title, item.platform, item.month, int(round(score)), kind)


def write_report(matches: list[Match], unknown: list[SheetGame], output_path: Path) -> None:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise RuntimeError("Install openpyxl to create Excel reports: pip install openpyxl") from exc

    wb = Workbook()
    ws = wb.active
    ws.title = "Wishlist Matches"
    headers = ["Steam Game", "Steam App ID", "Spreadsheet Match", "Platform", "HB Choice Month", "Confidence", "Match Type", "Steam Store"]
    ws.append(headers)
    for m in sorted(matches, key=lambda x: (-x.score, x.steam_title.casefold())):
        ws.append([
            m.steam_title, m.appid, m.sheet_title, m.platform, m.month,
            f"{m.score}%", m.match_type, f"https://store.steampowered.com/app/{m.appid}/"
        ])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="263B5E")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    widths = [34, 14, 38, 18, 22, 14, 18, 48]
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width

    if unknown:
        review = wb.create_sheet("Unknown Platform")
        review.append(["Spreadsheet Game", "Platform", "HB Choice Month", "Source Row"])
        for item in unknown:
            review.append([item.title, item.platform, item.month, item.row_number])
        for cell in review[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="6B5B35")
        review.freeze_panes = "A2"
        review.auto_filter.ref = review.dimensions
        for col, width in zip("ABCD", [42, 20, 24, 14]):
            review.column_dimensions[col].width = width

    wb.save(output_path)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Find Steam wishlist games that appear in your Numbers-exported game spreadsheet."
    )
    parser.add_argument("--spreadsheet", "-f", required=True, help="Numbers export (.xlsx or .csv)")
    parser.add_argument("--steam-profile", "-s", required=True, help="SteamID64 or Steam profile URL")
    parser.add_argument("--output", "-o", default="steam_wishlist_matches.xlsx", help="Output .xlsx report")
    parser.add_argument("--sheet", help="Worksheet name (defaults to the first worksheet)")
    parser.add_argument("--threshold", type=int, default=90, help="Automatic fuzzy-match threshold (default: 90)")
    parser.add_argument("--review-threshold", type=int, default=78, help="Review threshold (default: 78)")
    parser.add_argument("--include-extras", action="store_true", help="Allow obvious DLC/soundtrack/extra rows to match")
    args = parser.parse_args()

    if not (0 <= args.review_threshold <= args.threshold <= 100):
        parser.error("Thresholds must satisfy 0 <= review-threshold <= threshold <= 100.")

    spreadsheet = Path(args.spreadsheet).expanduser()
    output = Path(args.output).expanduser()
    if not spreadsheet.is_file():
        parser.error(f"Spreadsheet not found: {spreadsheet}")

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    try:
        print("Reading spreadsheet...")
        sheet_games, unknown = load_spreadsheet(spreadsheet, args.sheet)
        if not sheet_games:
            raise RuntimeError("No rows with a Steam platform were found. Check the Platform column.")
        if args.include_extras:
            global is_probable_dlc_or_extras
            is_probable_dlc_or_extras = lambda title: False

        print(f"Loaded {len(sheet_games)} Steam spreadsheet rows ({len(unknown)} with blank platform).")
        print("Resolving Steam profile...")
        steam_id = resolve_steam_id(args.steam_profile, session)
        print(f"SteamID64: {steam_id}")
        print("Fetching wishlist...")
        appids = fetch_wishlist(steam_id, session)
        print(f"Found {len(appids)} wishlist items.")
        print("Getting Steam game titles (cached between runs)...")
        cache_path = Path.home() / ".steam_wishlist_matcher_cache.json"
        names = fetch_app_names(appids, session, cache_path)

        matches: list[Match] = []
        unmatched_names = []
        for appid in appids:
            title = names.get(appid)
            if not title:
                continue
            match = best_match(title, sheet_games, args.threshold, args.review_threshold)
            if match:
                match.appid = appid
                matches.append(match)
            else:
                unmatched_names.append(title)

        write_report(matches, unknown, output)
        exact = sum(m.match_type == "Exact" for m in matches)
        strong = sum(m.match_type == "Strong fuzzy" for m in matches)
        review = sum(m.match_type == "Review" for m in matches)
        print("\nComparison complete.")
        print(f"Wishlist games: {len(appids)}")
        print(f"Matches: {len(matches)} (exact: {exact}, strong fuzzy: {strong}, review: {review})")
        print(f"No match: {len(unmatched_names)} (not included in report)")
        print(f"Report: {output.resolve()}")
        if unknown:
            print(f"Note: {len(unknown)} spreadsheet rows have no platform and are listed on a separate report tab.")
        return 0
    except requests.RequestException as exc:
        print(f"Network/Steam request failed: {exc}", file=sys.stderr)
        return 2
    except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
