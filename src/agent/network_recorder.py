"""
Network Traffic Recorder for WB CSC Calendar.

Logs into the website via Okta (using okta_auth.py), then keeps the browser
open so you can browse around.  Every API call the browser makes is silently
recorded and saved as:
  - recordings/<timestamp>_traffic.json   (structured, parseable by code)
  - recordings/<timestamp>_api_docs.md    (human-readable API documentation)
  - recordings/<timestamp>_traffic.har    (standard HAR — open in Chrome DevTools)

Usage:
    python network_recorder.py

Setup:
    Same as okta_auth.py — make sure .env is configured with your credentials.
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from okta_auth import (
    OKTA_EMAIL,
    OKTA_PASSWORD,
    MFA_TIMEOUT,
    TARGET_URL,
    save_token,
    _fill_okta_email,
    _fill_okta_password,
    _wait_for_redirect_token,
)

load_dotenv()

RECORDINGS_DIR = Path("recordings")


# ---------------------------------------------------------------------------
# NetworkRecorder — listens to browser events and captures all API traffic
# ---------------------------------------------------------------------------
class NetworkRecorder:
    """
    Attaches to a Playwright page and silently records every HTTP
    request and response going to the target domain.

    HOW IT WORKS:
      Think of it like adding an EventListener in JavaScript / Java.
      Playwright fires events whenever the browser sends or receives data.
      We hook into those events and append details to a list.

      page.on("request",  callback)  → fires when browser SENDS a request
      page.on("response", callback)  → fires when browser RECEIVES a response

    WHAT IT IGNORES:
      Anything NOT going to the target domain (CDN files, analytics, fonts, etc.)
    """

    def __init__(self, target_domain: str):
        self.target_domain = target_domain
        self.entries: list[dict] = []
        self._start_time = datetime.now(timezone.utc)

    def attach(self, page) -> None:
        """Register event listeners on the Playwright page."""
        page.on("request", self._on_request)
        page.on("response", self._on_response)

    # -- Event handlers (called automatically by Playwright) --

    def _on_request(self, request) -> None:
        """Fires every time the browser sends an HTTP request."""
        if self.target_domain not in request.url:
            return

        self.entries.append({
            "url": request.url,
            "method": request.method,
            "request_headers": dict(request.headers),
            "request_body": request.post_data,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            # These will be filled in by _on_response when the reply arrives
            "status": None,
            "response_headers": None,
            "response_body": None,
        })

    def _on_response(self, response) -> None:
        """Fires every time the browser receives an HTTP response."""
        if self.target_domain not in response.url:
            return

        try:
            body = response.text()
        except Exception:
            body = "<binary or unreadable>"

        # Find the matching request entry (walk backwards — most recent first)
        for entry in reversed(self.entries):
            if entry["url"] == response.url and entry["status"] is None:
                entry["status"] = response.status
                entry["response_headers"] = dict(response.headers)
                entry["response_body"] = body[:5000]
                break

    # -- Output generation --

    def stop(self) -> Path:
        """Save all recorded traffic to JSON + Markdown files."""
        RECORDINGS_DIR.mkdir(exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        json_path = RECORDINGS_DIR / f"{timestamp}_traffic.json"
        md_path = RECORDINGS_DIR / f"{timestamp}_api_docs.md"

        # Only include entries that got a response
        api_entries = [e for e in self.entries if e["status"] is not None]

        json_path.write_text(json.dumps(api_entries, indent=2, default=str))
        md_path.write_text(self._generate_markdown(api_entries))

        print(f"\n[+] Recorded {len(api_entries)} API calls")
        print(f"    JSON : {json_path}")
        print(f"    Docs : {md_path}")
        return RECORDINGS_DIR

    def _generate_markdown(self, entries: list[dict]) -> str:
        """Build a human-readable Markdown API doc from recorded traffic."""
        lines = [
            "# API Traffic Recording",
            "",
            f"**Target:** {self.target_domain}",
            f"**Recorded:** {self._start_time.strftime('%Y-%m-%d %H:%M:%S UTC')}",
            f"**Total Calls:** {len(entries)}",
            "",
            "---",
            "",
        ]

        # ── Summary table: group by endpoint (method + path) ──
        endpoints: dict[str, list[dict]] = {}
        for entry in entries:
            parsed = urlparse(entry["url"])
            key = f"{entry['method']} {parsed.path}"
            endpoints.setdefault(key, []).append(entry)

        lines.append("## Summary of Endpoints\n")
        lines.append("| # | Method | Path | Calls | Status Codes |")
        lines.append("|---|--------|------|-------|--------------|")
        for i, (key, calls) in enumerate(endpoints.items(), 1):
            method, path = key.split(" ", 1)
            statuses = sorted(set(str(c["status"]) for c in calls))
            lines.append(
                f"| {i} | `{method}` | `{path}` | {len(calls)} | {', '.join(statuses)} |"
            )

        # ── Detailed section per endpoint ──
        lines.append("\n---\n")
        lines.append("## Endpoint Details\n")

        for key, calls in endpoints.items():
            method, path = key.split(" ", 1)
            sample = calls[0]

            lines.append(f"### `{method} {path}`\n")
            lines.append(f"**Full URL:** `{sample['url']}`\n")
            lines.append(f"**Times Called:** {len(calls)}\n")

            # Request body (only for POST/PUT/PATCH)
            if sample["request_body"]:
                lines.append("**Request Body (sample):**\n")
                lines.append("```json")
                lines.append(_pretty_json(sample["request_body"]))
                lines.append("```\n")

            # Response
            lines.append(f"**Response Status:** `{sample['status']}`\n")

            if sample["response_body"] and sample["response_body"] != "<binary or unreadable>":
                lines.append("**Response Body (sample, first 2000 chars):**\n")
                lines.append("```json")
                lines.append(_pretty_json(sample["response_body"][:2000]))
                lines.append("```\n")

            # Key headers
            req_h = sample.get("request_headers", {})
            notable = {
                k: v for k, v in req_h.items()
                if k.lower() in ("authorization", "content-type", "accept", "x-correlation-id")
            }
            if notable:
                lines.append("**Key Request Headers:**\n")
                for k, v in notable.items():
                    display = v[:40] + "..." if len(v) > 40 else v
                    lines.append(f"- `{k}`: `{display}`")
                lines.append("")

            lines.append("---\n")

        return "\n".join(lines)


def _pretty_json(text: str) -> str:
    """Try to pretty-print a JSON string; return as-is if not valid JSON."""
    try:
        return json.dumps(json.loads(text), indent=2)
    except (json.JSONDecodeError, TypeError):
        return text


# ---------------------------------------------------------------------------
# Main — login then record
# ---------------------------------------------------------------------------
def main():
    print(f"\n{'='*60}")
    print("  Network Traffic Recorder")
    print(f"{'='*60}")
    print(f"  Target : {TARGET_URL}")
    print(f"  Email  : {OKTA_EMAIL}")
    print(f"  Output : {RECORDINGS_DIR}/")
    print(f"{'='*60}\n")

    if not OKTA_EMAIL or not OKTA_PASSWORD:
        print("[!] OKTA_EMAIL and OKTA_PASSWORD must be set in .env")
        sys.exit(1)

    target_domain = urlparse(TARGET_URL).netloc

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, slow_mo=100)

        # Set up HAR recording (standard format — importable into Chrome DevTools)
        RECORDINGS_DIR.mkdir(exist_ok=True)
        har_path = RECORDINGS_DIR / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_traffic.har"

        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            record_har_path=str(har_path),
            record_har_url_filter=f"**/*{target_domain}*/**",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()

        # ── Login via Okta (reuses functions from okta_auth.py) ──
        print("[1/5] Navigating to target URL...")
        page.goto(TARGET_URL, wait_until="networkidle", timeout=30_000)
        print(f"      Landed on: {page.url}")

        print("[2/5] Filling email...")
        _fill_okta_email(page)

        print("[3/5] Filling password...")
        _fill_okta_password(page)

        print(f"[4/5] Waiting for 2FA push approval (up to {MFA_TIMEOUT}s)...")
        print("      >>> Check your Okta Verify app on your phone! <<<")
        token = _wait_for_redirect_token(page)

        print(f"\n[5/5] Authentication successful!")
        print(f"      Token (first 50 chars): {token[:50]}...")
        save_token(token)

        # ── Start recording all network traffic ──
        recorder = NetworkRecorder(target_domain)
        recorder.attach(page)

        print(f"\n{'='*60}")
        print("  RECORDING MODE ACTIVE")
        print(f"{'='*60}")
        print("  The browser is open. Browse the website normally.")
        print("  Every API call to your backend is being recorded.")
        print("")
        print("  When done, come back here and press ENTER to stop.")
        print(f"{'='*60}\n")

        try:
            input("  >>> Press ENTER to stop recording... <<<\n")
        except KeyboardInterrupt:
            print("\n  Stopping...")

        # ── Save all recordings ──
        recorder.stop()
        context.close()
        print(f"    HAR  : {har_path}")
        browser.close()

    print(f"\n[+] Done! Check the {RECORDINGS_DIR}/ folder for your files.")


if __name__ == "__main__":
    main()
