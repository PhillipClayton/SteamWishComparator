#!/usr/bin/env python3
"""Local web interface for comparing a Steam wishlist with a game spreadsheet."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import tempfile
import threading
import time
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import requests

from steam_matcher import (
    Match,
    fetch_app_names,
    fetch_wishlist,
    load_spreadsheet,
    resolve_steam_id,
    write_report,
    USER_AGENT,
    best_match,
)

ROOT = Path(__file__).resolve().parent
PAGE_PATH = ROOT / "web" / "index.html"
MAX_UPLOAD_SIZE = 25 * 1024 * 1024
ARTIFACT_TTL_SECONDS = 60 * 60
STEAM_REQUESTS_PER_MINUTE = 12
artifacts: dict[str, tuple[float, bytes]] = {}
artifacts_lock = threading.Lock()
steam_request_counts: dict[tuple[str, int], int] = {}
steam_request_lock = threading.Lock()


def allow_steam_request(client_ip: str) -> bool:
    window = int(time.time() // 60)
    with steam_request_lock:
        expired = [key for key in steam_request_counts if key[1] < window]
        for key in expired:
            del steam_request_counts[key]
        key = (client_ip, window)
        if steam_request_counts.get(key, 0) >= STEAM_REQUESTS_PER_MINUTE:
            return False
        steam_request_counts[key] = steam_request_counts.get(key, 0) + 1
        return True


def parse_multipart(content_type: str, body: bytes) -> dict[str, tuple[str | None, bytes]]:
    headers = (
        f"Content-Type: {content_type}\r\n"
        "MIME-Version: 1.0\r\n\r\n"
    ).encode("ascii", errors="strict")
    message = BytesParser(policy=policy.default).parsebytes(headers + body)
    if not message.is_multipart():
        raise ValueError("Submit the spreadsheet using the upload form.")

    fields: dict[str, tuple[str | None, bytes]] = {}
    for part in message.iter_parts():
        field_name = part.get_param("name", header="content-disposition")
        if not field_name:
            continue
        payload = part.get_payload(decode=True) or b""
        fields[field_name] = (part.get_filename(), payload)
    return fields


def compare_upload(filename: str | None, profile: str, content: bytes) -> tuple[dict, str]:
    suffix = Path(filename).suffix.lower() if filename else ""
    if filename and suffix not in {".csv", ".xlsx", ".xlsm"}:
        raise ValueError("Upload a .csv, .xlsx, or .xlsm spreadsheet.")
    if not profile.strip():
        raise ValueError("Enter a Steam username, SteamID64, or profile URL.")
    if filename and not content:
        raise ValueError("The uploaded spreadsheet is empty.")

    with tempfile.TemporaryDirectory(prefix="steam-wishlist-") as workdir:
        work = Path(workdir)
        sheet_games = []
        unknown = []
        if filename:
            spreadsheet = work / f"upload{suffix}"
            spreadsheet.write_bytes(content)
            sheet_games, unknown = load_spreadsheet(spreadsheet)
            if not sheet_games:
                raise ValueError("No rows with a named platform were found. Check the Platform column.")

        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT})
        steam_id = resolve_steam_id(profile, session)
        appids = fetch_wishlist(steam_id, session)
        names = fetch_app_names(
            appids,
            session,
            Path.home() / ".steam_wishlist_matcher_cache.json",
        )

        matches: list[Match] = []
        matched_appids: set[int] = set()
        for appid in appids:
            title = names.get(appid)
            if not title:
                continue
            match = best_match(title, sheet_games, threshold=90, review_threshold=78)
            if match:
                match.appid = appid
                matches.append(match)
                matched_appids.add(appid)

        output_path = work / "steam_wishlist_matches.xlsx"
        write_report(matches, unknown, output_path)
        report = output_path.read_bytes()

    exact = [match for match in matches if match.match_type == "Exact"]
    strong = [match for match in matches if match.match_type == "Strong fuzzy"]
    review = [match for match in matches if match.match_type == "Review"]
    token = secrets.token_urlsafe(24)
    now = time.time()
    with artifacts_lock:
        expired = [key for key, (created, _) in artifacts.items()
                   if now - created > ARTIFACT_TTL_SECONDS]
        for key in expired:
            del artifacts[key]
        artifacts[token] = (now, report)

    def serialize(match: Match) -> dict:
        return {
            "steam_title": match.steam_title,
            "appid": match.appid,
            "sheet_title": match.sheet_title,
            "platform": match.platform,
            "month": match.month,
            "score": match.score,
            "match_type": match.match_type,
        }

    result = {
        "steam_id": steam_id,
        "uploaded_filename": Path(filename).name if filename else "No game list provided",
        "wishlist_items": len(appids),
        "match_count": len(matches),
        "no_match": max(0, len(appids) - len(matches)),
        "unknown_platform": len(unknown),
        "exact": [serialize(match) for match in exact],
        "strong_fuzzy": [serialize(match) for match in strong],
        "review": [serialize(match) for match in review],
        "unmatched_games": [
            {"appid": appid, "name": names[appid]}
            for appid in appids
            if appid not in matched_appids and appid in names
        ],
        "download_url": f"/api/download/{token}",
    }
    return result, token


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "SteamWishlistMatcher"

    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
            "frame-ancestors 'none'; base-uri 'none'",
        )
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(
            status,
            json.dumps(payload).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _steam_cors_headers(self) -> dict[str, str] | None:
        allowed_origin = os.environ.get("PAGES_ORIGIN", "").rstrip("/")
        if self.headers.get("Origin") != allowed_origin or not allowed_origin:
            return None
        return {
            "Access-Control-Allow-Origin": allowed_origin,
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Max-Age": "86400",
            "Vary": "Origin",
        }

    def do_OPTIONS(self) -> None:
        if urlsplit(self.path).path != "/api/steam":
            self._json(404, {"error": "Not found."})
            return
        headers = self._steam_cors_headers()
        if not headers:
            self._json(403, {"error": "This website is not allowed to use the Steam proxy."})
            return
        self.send_response(204)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/":
            try:
                self._send(200, PAGE_PATH.read_bytes(), "text/html; charset=utf-8")
            except OSError:
                self._json(500, {"error": "The web interface could not be loaded."})
            return
        static_files = {
            "/styles.css": (ROOT / "web" / "styles.css", "text/css; charset=utf-8"),
            "/config.js": (ROOT / "web" / "config.js", "text/javascript; charset=utf-8"),
            "/app.js": (ROOT / "web" / "app.js", "text/javascript; charset=utf-8"),
        }
        if path in static_files:
            file_path, content_type = static_files[path]
            try:
                self._send(200, file_path.read_bytes(), content_type)
            except OSError:
                self._json(500, {"error": "A web interface asset could not be loaded."})
            return

        match = re.fullmatch(r"/api/download/([A-Za-z0-9_-]+)", path)
        if match:
            token = match.group(1)
            with artifacts_lock:
                artifact = artifacts.get(token)
            if not artifact or time.time() - artifact[0] > ARTIFACT_TTL_SECONDS:
                self._json(404, {"error": "This report has expired. Run the comparison again."})
                return
            body = artifact[1]
            self.send_response(200)
            self.send_header(
                "Content-Type",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            self.send_header(
                "Content-Disposition",
                'attachment; filename="steam_wishlist_matches.xlsx"',
            )
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
            return

        self._json(404, {"error": "Not found."})

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/steam":
            self._steam_data()
            return
        if path != "/api/compare":
            self._json(404, {"error": "Not found."})
            return

        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            self._json(403, {"error": "Requests must come from this local application."})
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._json(400, {"error": "Invalid request size."})
            return
        if content_length <= 0 or content_length > MAX_UPLOAD_SIZE:
            self._json(413, {"error": "Upload a spreadsheet smaller than 25 MB."})
            return

        try:
            fields = parse_multipart(
                self.headers.get("Content-Type", ""),
                self.rfile.read(content_length),
            )
            file_name, content = fields.get("spreadsheet", (None, b""))
            profile = fields.get("profile", (None, b""))[1].decode("utf-8").strip()
            result, _ = compare_upload(file_name, profile, content)
            self._json(200, result)
        except (ValueError, UnicodeDecodeError) as exc:
            self._json(400, {"error": str(exc)})
        except requests.RequestException as exc:
            self._json(502, {"error": f"Steam could not be reached: {exc}"})
        except (RuntimeError, OSError) as exc:
            self._json(400, {"error": str(exc)})

    def _steam_data(self) -> None:
        headers = self._steam_cors_headers()
        if not headers:
            self._json(403, {"error": "This website is not allowed to use the Steam proxy."})
            return
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            self._send_json(415, {"error": "Send a JSON request."}, headers)
            return
        if not allow_steam_request(self.client_address[0]):
            self._send_json(429, {"error": "Too many Steam requests. Try again in a minute."}, headers)
            return
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "Invalid request size."}, headers)
            return
        if content_length <= 0 or content_length > 8192:
            self._send_json(413, {"error": "Invalid request size."}, headers)
            return
        try:
            payload = json.loads(self.rfile.read(content_length))
            profile = payload.get("profile") if isinstance(payload, dict) else None
            if not isinstance(profile, str) or not profile.strip():
                raise ValueError("Enter a Steam username, SteamID64, or profile URL.")
            if len(profile) > 2048:
                raise ValueError("Steam profile input is too long.")

            session = requests.Session()
            session.headers.update({"User-Agent": USER_AGENT})
            steam_id = resolve_steam_id(profile.strip(), session)
            appids = fetch_wishlist(steam_id, session)
            names = fetch_app_names(
                appids,
                session,
                Path.home() / ".steam_wishlist_matcher_cache.json",
            )
            result = {
                "steam_id": steam_id,
                "wishlist_items": len(appids),
                "games": [
                    {"appid": appid, "name": names[appid]}
                    for appid in appids
                    if appid in names
                ],
            }
            self._send(
                200,
                json.dumps(result).encode("utf-8"),
                "application/json; charset=utf-8",
                headers,
            )
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(400, {"error": str(exc)}, headers)
        except requests.RequestException as exc:
            self._send_json(502, {"error": f"Steam could not be reached: {exc}"}, headers)
        except (RuntimeError, OSError) as exc:
            self._send_json(502, {"error": str(exc)}, headers)

    def _send_json(self, status: int, payload: dict, headers: dict[str, str]) -> None:
        self._send(
            status,
            json.dumps(payload).encode("utf-8"),
            "application/json; charset=utf-8",
            headers,
        )

    def log_message(self, format: str, *args) -> None:
        print(f"[web] {self.address_string()} {format % args}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local Steam wishlist comparison web app.")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")), help="Web server port (default: 8000)")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("0.0.0.0", args.port), RequestHandler)
    print(f"Steam Wishlist Matcher is ready on port {args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
