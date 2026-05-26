"""
STECO-4012 Test: Title image is missing in exported Marketing report
               if report is closed before saving.

Logs into CSC Stage, finds the Marketing report, tests the export flow,
and captures screenshots at every step.

Run:
    uv run test_steco_4012.py
"""

import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout

load_dotenv()

_here = Path(__file__).resolve().parent
sys.path.insert(0, str(_here / "src" / "agent"))

from okta_auth import (
    _fill_okta_email,
    _fill_okta_password,
    _select_push_notification,
    _wait_for_redirect_token,
    save_token,
    load_cached_token,
    OKTA_EMAIL,
    MFA_TIMEOUT,
)

SCREENSHOT_DIR = _here / "test_screenshots" / "steco4012"
SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

TARGET_URL = "https://cscalendar-stage.warnerbros.com"
_step = 0


def _p(msg: str):
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("ascii", errors="replace").decode("ascii"))


def shot(page, name: str) -> str:
    global _step
    _step += 1
    fname = f"{_step:02d}_{name}.png"
    page.screenshot(path=str(SCREENSHOT_DIR / fname), full_page=False)
    _p(f"  [Screenshot {_step}] {fname}")
    return fname


def ensure_logged_in(page) -> str:
    """Login to CSC stage via Okta — same browser session."""
    _p("\n--- Authenticating ---")
    page.goto(TARGET_URL, wait_until="networkidle", timeout=60_000)
    time.sleep(2)

    if "/calendar" in page.url:
        _p("  Already authenticated.")
        return load_cached_token() or ""

    _p("  On Okta login page. Authenticating...")
    shot(page, "okta_login")
    _fill_okta_email(page)
    _fill_okta_password(page)
    page.wait_for_timeout(2000)
    _select_push_notification(page)

    _p(f"\n  >>> Approve Okta Verify push on your phone! <<<\n")
    token = _wait_for_redirect_token(page, target_url=TARGET_URL)
    save_token(token)
    page.wait_for_load_state("networkidle", timeout=30_000)
    page.wait_for_timeout(3000)
    _p(f"  Logged in. Now on: {page.url}")
    return token


def explore_sidebar(page):
    """Click through sidebar icons to find the Marketing report section."""
    _p("\n--- Step 1: Explore Sidebar Navigation ---")

    page.goto(f"{TARGET_URL}/calendar", wait_until="networkidle", timeout=30_000)
    page.wait_for_timeout(3000)
    shot(page, "calendar_landing")

    # Get all sidebar icons/links
    sidebar_items = page.evaluate("""() => {
        const sidebar = document.querySelector('app-sidebar, [class*="sidebar"], nav');
        if (!sidebar) return [];
        const items = sidebar.querySelectorAll('a, button, [role="link"], [routerLink]');
        return Array.from(items).map((el, i) => ({
            index: i,
            tag: el.tagName,
            text: (el.innerText || '').trim().substring(0, 50),
            href: el.href || el.getAttribute('routerLink') || '',
            title: el.title || el.getAttribute('aria-label') || '',
            cls: (el.className || '').toString().substring(0, 80),
        }));
    }""")

    _p(f"  Sidebar items found: {len(sidebar_items)}")
    for item in sidebar_items:
        label = item['title'] or item['text'] or item['href'] or f"icon-{item['index']}"
        _p(f"    [{item['index']}] {label} (href={item['href']})")

    # Click each sidebar icon and capture what page it leads to
    sidebar_els = page.query_selector_all(
        'app-sidebar a, app-sidebar button, '
        '[class*="sidebar"] a, [class*="sidebar"] button'
    )

    _p(f"\n  Clicking through {len(sidebar_els)} sidebar elements...")
    for i, el in enumerate(sidebar_els):
        try:
            if not el.is_visible():
                continue
            title = el.get_attribute("title") or el.get_attribute("aria-label") or ""
            el.click()
            page.wait_for_timeout(2000)
            page.wait_for_load_state("networkidle", timeout=10_000)
            current_url = page.url
            page_title = page.title()
            _p(f"    Sidebar [{i}] '{title}' -> {current_url}")
            shot(page, f"sidebar_{i}_{title.replace(' ', '_')[:20] or 'icon'}")
        except Exception as e:
            _p(f"    Sidebar [{i}] error: {e}")


def find_title_with_image(page):
    """Navigate to a view where titles with images are visible."""
    _p("\n--- Step 2: Find a Title with an Image ---")

    # Try title-view which might show title details with images
    page.goto(f"{TARGET_URL}/calendar", wait_until="networkidle", timeout=30_000)
    page.wait_for_timeout(3000)

    # Click on a title/event in the calendar to open its details
    title_selectors = [
        '.event-card', '.title-card', '.calendar-event',
        '[class*="event"]', '[class*="title-item"]',
        '.fc-event', '.fc-daygrid-event',
        'td[class*="event"]', 'div[class*="event"]',
        '.ag-row', '[role="row"]',
    ]

    for sel in title_selectors:
        try:
            events = page.query_selector_all(sel)
            if events:
                _p(f"  Found {len(events)} elements matching '{sel}'")
                # Click the first visible event
                for ev in events[:5]:
                    if ev.is_visible():
                        text = ev.inner_text().strip()[:60]
                        _p(f"    Clicking: {text}")
                        ev.click()
                        page.wait_for_timeout(2000)
                        shot(page, "title_clicked")

                        # Check if a flyout/detail panel opened
                        flyout = page.query_selector(
                            'app-event-detail-flyout, app-base-flyout, '
                            '[class*="flyout"], [class*="detail"], '
                            '[class*="drawer"], [class*="panel"]'
                        )
                        if flyout and flyout.is_visible():
                            _p("  Detail flyout opened!")
                            shot(page, "title_detail_flyout")

                            # Look for image in the detail
                            images = flyout.query_selector_all('img')
                            _p(f"  Images in flyout: {len(images)}")
                            for img in images:
                                src = img.get_attribute("src") or ""
                                alt = img.get_attribute("alt") or ""
                                _p(f"    Image: alt='{alt}' src='{src[:80]}'")
                        return True
                break
        except Exception as e:
            _p(f"    Error with {sel}: {e}")

    # Also look for title images directly on the page
    all_images = page.evaluate("""() => {
        return Array.from(document.querySelectorAll('img')).map(img => ({
            src: img.src.substring(0, 100),
            alt: img.alt,
            width: img.width,
            height: img.height,
            visible: img.offsetParent !== null,
        })).filter(i => i.visible && i.width > 20);
    }""")

    _p(f"\n  All visible images on page ({len(all_images)}):")
    for img in all_images[:15]:
        _p(f"    {img['width']}x{img['height']} alt='{img['alt']}' src={img['src']}")

    return False


def find_marketing_report(page):
    """Look for the Marketing report feature."""
    _p("\n--- Step 3: Find Marketing Report ---")

    # Search for "marketing", "report", "export" elements
    report_selectors = [
        'a:has-text("Marketing")', 'button:has-text("Marketing")',
        'a:has-text("Report")', 'button:has-text("Report")',
        'a:has-text("Export")', 'button:has-text("Export")',
        '[class*="marketing"]', '[class*="report"]', '[class*="export"]',
        'mat-icon:has-text("download")', 'mat-icon:has-text("file_download")',
        'button:has-text("Download")', 'a:has-text("Download")',
        '[aria-label*="export"]', '[aria-label*="report"]',
        '[aria-label*="marketing"]', '[aria-label*="download"]',
        '[title*="Export"]', '[title*="Report"]', '[title*="Marketing"]',
    ]

    for sel in report_selectors:
        try:
            el = page.wait_for_selector(sel, timeout=1_500)
            if el and el.is_visible():
                text = el.inner_text().strip()[:50]
                _p(f"  Found: '{text}' ({sel})")
                shot(page, f"report_element_{text.replace(' ', '_')[:20]}")

                el.click()
                page.wait_for_timeout(2000)
                shot(page, "after_report_click")
                return True
        except PwTimeout:
            continue

    # Check all interactive elements for anything report/export related
    all_buttons = page.evaluate("""() => {
        const els = document.querySelectorAll('a, button, [role="menuitem"], mat-icon');
        return Array.from(els).map(el => ({
            tag: el.tagName,
            text: (el.innerText || '').trim().substring(0, 60),
            title: el.title || el.getAttribute('aria-label') || '',
            cls: (el.className || '').toString().substring(0, 60),
            visible: el.offsetParent !== null,
        })).filter(el => el.visible && (
            el.text.toLowerCase().includes('report') ||
            el.text.toLowerCase().includes('export') ||
            el.text.toLowerCase().includes('marketing') ||
            el.text.toLowerCase().includes('download') ||
            el.title.toLowerCase().includes('report') ||
            el.title.toLowerCase().includes('export') ||
            el.title.toLowerCase().includes('marketing')
        ));
    }""")

    _p(f"\n  Elements containing 'report/export/marketing' ({len(all_buttons)}):")
    for btn in all_buttons:
        _p(f"    [{btn['tag']}] text='{btn['text']}' title='{btn['title']}'")

    return False


def try_all_routes(page):
    """Try potential routes for marketing/report features."""
    _p("\n--- Step 4: Try Potential Report Routes ---")

    routes = [
        "/marketing", "/reports", "/marketing-report",
        "/export", "/title-view", "/title-management",
    ]

    for route in routes:
        url = f"{TARGET_URL}{route}"
        _p(f"  Trying: {url}")
        try:
            page.goto(url, wait_until="networkidle", timeout=15_000)
            page.wait_for_timeout(2000)
            current = page.url
            _p(f"    -> {current}")
            if route.lstrip("/") in current and "calendar" not in current.split("/")[-1]:
                shot(page, f"route_{route.replace('/', '_').strip('_')}")

                # Check for title images on this page
                images = page.query_selector_all('img[src*="title"], img[src*="poster"], img[class*="title"]')
                _p(f"    Title images found: {len(images)}")
        except Exception as e:
            _p(f"    Error: {e}")


def explore_title_detail_and_export(page):
    """Open a title detail page and look for export/marketing report options."""
    _p("\n--- Step 5: Explore Title Detail for Export Options ---")

    page.goto(f"{TARGET_URL}/calendar", wait_until="networkidle", timeout=30_000)
    page.wait_for_timeout(3000)

    # Try clicking on "Show more" buttons to expand calendar entries
    show_more = page.query_selector_all('button:has-text("Show more")')
    if show_more:
        _p(f"  Found {len(show_more)} 'Show more' buttons. Clicking first one...")
        show_more[0].click()
        page.wait_for_timeout(2000)
        shot(page, "show_more_expanded")

    # Try to click on any title text in the calendar
    clickable = page.evaluate("""() => {
        const els = document.querySelectorAll('[class*="event"], [class*="title"], [class*="item"]');
        return Array.from(els).filter(el => {
            const text = (el.innerText || '').trim();
            return el.offsetParent !== null && text.length > 3 && text.length < 60;
        }).slice(0, 10).map(el => ({
            text: el.innerText.trim().substring(0, 50),
            cls: (el.className || '').toString().substring(0, 60),
            tag: el.tagName,
        }));
    }""")

    _p(f"\n  Clickable title-like elements ({len(clickable)}):")
    for c in clickable:
        _p(f"    [{c['tag']}] '{c['text']}' class={c['cls']}")

    # Try double-clicking or right-clicking titles for context menus
    title_elements = page.query_selector_all(
        '[class*="event-title"], [class*="title-name"], '
        '[class*="event-text"], [class*="calendar-item"]'
    )
    if title_elements:
        for te in title_elements[:3]:
            if te.is_visible():
                text = te.inner_text().strip()[:40]
                _p(f"\n  Trying to click title: '{text}'")
                te.click()
                page.wait_for_timeout(2000)
                shot(page, f"title_{text.replace(' ', '_')[:15]}_clicked")

                # Check if detail opened
                detail = page.query_selector(
                    '[class*="flyout"], [class*="detail"], [class*="drawer"], '
                    '[class*="modal"], [class*="dialog"], [class*="panel"]:not([class*="filter"])'
                )
                if detail and detail.is_visible():
                    _p("  Detail panel opened!")
                    shot(page, "detail_panel")

                    # Look for export/download/marketing buttons inside
                    export_btns = detail.query_selector_all(
                        'button:has-text("Export"), button:has-text("Download"), '
                        'button:has-text("Marketing"), button:has-text("Report"), '
                        'a:has-text("Export"), mat-icon'
                    )
                    _p(f"  Export/download buttons in detail: {len(export_btns)}")
                    for eb in export_btns:
                        etext = eb.inner_text().strip()[:40]
                        _p(f"    Button: '{etext}'")

                    # Check for images (title poster/image)
                    imgs = detail.query_selector_all('img')
                    _p(f"  Images in detail: {len(imgs)}")
                    for img in imgs:
                        src = img.get_attribute("src") or ""
                        _p(f"    img src: {src[:80]}")

                    # Capture full detail content
                    detail_text = detail.inner_text()[:2000]
                    _p(f"\n  Detail text:\n{detail_text}")

                    shot(page, "detail_full")
                    break

    shot(page, "final_exploration")


def dump_all_routes_and_components(page):
    """Dump Angular router config and all component selectors for reference."""
    _p("\n--- Step 6: Dump App Routes & Components ---")

    routes = page.evaluate("""() => {
        // Try to get Angular router config
        const routerEl = document.querySelector('router-outlet');
        const allEls = document.querySelectorAll('*');
        const customTags = new Set();
        for (const el of allEls) {
            const tag = el.tagName.toLowerCase();
            if (tag.includes('-') && !tag.startsWith('ng-')) {
                customTags.add(tag);
            }
        }
        return Array.from(customTags).sort();
    }""")

    _p(f"\n  Angular custom components ({len(routes)}):")
    for r in routes:
        _p(f"    <{r}>")

    # Save for reference
    (SCREENSHOT_DIR / "angular_components.json").write_text(
        json.dumps(routes, indent=2), encoding="utf-8"
    )


def main():
    _p("""
+----------------------------------------------------------+
|  STECO-4012: Title image missing in exported Marketing   |
|              report if report is closed before saving     |
|  Environment: STAGE                                      |
+----------------------------------------------------------+
    """)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, slow_mo=200)
        context = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/145.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()

        try:
            ensure_logged_in(page)
            explore_sidebar(page)
            find_title_with_image(page)
            find_marketing_report(page)
            try_all_routes(page)
            explore_title_detail_and_export(page)
            dump_all_routes_and_components(page)

        except Exception as e:
            _p(f"\n  ERROR: {e}")
            shot(page, "error_state")
            import traceback
            traceback.print_exc()
        finally:
            _p(f"\n  Screenshots saved to: {SCREENSHOT_DIR}")
            _p(f"  Total screenshots: {_step}")
            _p("\n  Browser stays open 60s for manual inspection. Ctrl+C to close.")
            try:
                page.wait_for_timeout(60_000)
            except (KeyboardInterrupt, Exception):
                pass
            browser.close()


if __name__ == "__main__":
    main()
