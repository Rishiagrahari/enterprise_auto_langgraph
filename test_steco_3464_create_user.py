"""
STECO-3464 Detailed Test: Navigate to User Management, click Create,
and capture the account creation flow + email notification behavior.

Uses cached token from previous login. If expired, re-authenticates.

Run:
    uv run test_steco_3464_create_user.py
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

SCREENSHOT_DIR = _here / "test_screenshots"
SCREENSHOT_DIR.mkdir(exist_ok=True)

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
    fname = f"steco3464_{_step:02d}_{name}.png"
    page.screenshot(path=str(SCREENSHOT_DIR / fname), full_page=False)
    _p(f"  [Screenshot {_step}] {fname}")
    return fname


def ensure_logged_in(page) -> str:
    """Login to CSC stage. Tries cached token first, falls back to Okta flow."""
    _p("\n--- Authenticating ---")

    page.goto(TARGET_URL, wait_until="networkidle", timeout=60_000)
    time.sleep(2)

    # Check if we landed on the calendar (already logged in via session cookies)
    if "/calendar" in page.url or TARGET_URL.rstrip("/") == page.url.rstrip("/"):
        # Try navigating to calendar to confirm
        page.goto(f"{TARGET_URL}/calendar", wait_until="networkidle", timeout=30_000)
        time.sleep(2)
        if "/calendar" in page.url:
            _p("  Already authenticated (session cookies valid).")
            token = load_cached_token() or ""
            return token

    # We're on the Okta login page -- do the full login
    _p("  On Okta login page. Authenticating...")
    shot(page, "okta_login_page")

    _fill_okta_email(page)
    _fill_okta_password(page)
    page.wait_for_timeout(2000)
    _select_push_notification(page)

    _p(f"\n  >>> Approve the Okta Verify push on your phone! <<<\n")
    token = _wait_for_redirect_token(page, target_url=TARGET_URL)
    save_token(token)

    page.wait_for_load_state("networkidle", timeout=30_000)
    page.wait_for_timeout(3000)
    _p(f"  Logged in. Now on: {page.url}")
    return token


def test_user_management_page(page):
    """Navigate to User Management and capture the page."""
    _p("\n--- Step 1: Navigate to User Admin ---")
    page.goto(f"{TARGET_URL}/user-management", wait_until="networkidle", timeout=30_000)
    page.wait_for_timeout(3000)
    shot(page, "user_admin_page")
    _p(f"  On: {page.url}")

    # Capture the user table info
    users = page.evaluate("""() => {
        const rows = document.querySelectorAll('table tbody tr, .ag-row, [role="row"]');
        return Array.from(rows).slice(0, 20).map(r => {
            const cells = r.querySelectorAll('td, .ag-cell, [role="gridcell"]');
            return Array.from(cells).map(c => c.innerText.trim().substring(0, 50));
        });
    }""")
    _p(f"\n  User table ({len(users)} rows visible):")
    for row in users[:10]:
        _p(f"    {' | '.join(row)}")


def test_create_user_button(page):
    """Click the + Create button and capture the dialog/form."""
    _p("\n--- Step 2: Click '+ Create' Button ---")

    create_selectors = [
        'button:has-text("Create")',
        'button:has-text("+ Create")',
        'a:has-text("Create")',
        '[class*="create"]',
        'button.create-btn',
    ]

    for sel in create_selectors:
        try:
            btn = page.wait_for_selector(sel, timeout=3_000)
            if btn and btn.is_visible():
                _p(f"  Found Create button: {sel}")
                shot(page, "create_button_visible")
                btn.click()
                page.wait_for_timeout(2000)
                shot(page, "create_dialog_opened")
                return True
        except PwTimeout:
            continue

    _p("  Create button not found!")
    return False


def explore_create_form(page):
    """Explore the create user form/dialog and capture all fields."""
    _p("\n--- Step 3: Explore Create User Form ---")

    # Check for dialog/modal/overlay
    dialog_selectors = [
        '.mat-dialog-container', '.cdk-overlay-pane', '.modal',
        '[role="dialog"]', '.dialog', '.popup', '.overlay',
        'mat-dialog-container', '.mat-mdc-dialog-container',
    ]

    for sel in dialog_selectors:
        try:
            dialog = page.wait_for_selector(sel, timeout=3_000)
            if dialog and dialog.is_visible():
                _p(f"  Found dialog: {sel}")
                break
        except PwTimeout:
            continue

    # Capture all form fields
    fields = page.evaluate("""() => {
        const inputs = document.querySelectorAll(
            'input, select, textarea, mat-select, [role="combobox"], [role="listbox"]'
        );
        return Array.from(inputs).map(el => ({
            tag: el.tagName,
            type: el.type || '',
            name: el.name || '',
            placeholder: el.placeholder || '',
            label: el.getAttribute('aria-label') || el.getAttribute('formcontrolname') || '',
            id: el.id || '',
            cls: (el.className || '').toString().substring(0, 60),
            visible: el.offsetParent !== null,
        })).filter(f => f.visible);
    }""")

    _p(f"\n  Form fields ({len(fields)}):")
    for f in fields:
        label = f['label'] or f['placeholder'] or f['name'] or f['id']
        _p(f"    [{f['tag']} type={f['type']}] {label}")

    # Look specifically for email-related fields and checkboxes
    email_fields = page.query_selector_all(
        'input[type="email"], input[name*="email"], input[placeholder*="email"], '
        'input[placeholder*="Email"], [formcontrolname*="email"]'
    )
    _p(f"\n  Email input fields found: {len(email_fields)}")
    for ef in email_fields:
        _p(f"    Placeholder: {ef.get_attribute('placeholder') or 'N/A'}")

    # Look for email notification checkbox or toggle
    checkboxes = page.query_selector_all(
        'mat-checkbox, input[type="checkbox"], .mat-slide-toggle, '
        '[role="checkbox"], [role="switch"]'
    )
    _p(f"  Checkboxes/toggles found: {len(checkboxes)}")
    for cb in checkboxes:
        label = cb.inner_text().strip() if cb.inner_text() else ""
        _p(f"    Checkbox: {label}")

    # Capture all visible text in the dialog
    dialog_text = page.evaluate("""() => {
        const dialog = document.querySelector(
            '.mat-dialog-container, .cdk-overlay-pane, [role="dialog"], .modal'
        );
        if (dialog) return dialog.innerText;
        return '';
    }""")
    if dialog_text:
        _p(f"\n  Dialog full text:\n{dialog_text[:2000]}")

    # Look for any label or text mentioning "email" or "notification"
    email_labels = page.query_selector_all(
        'label:has-text("email"), label:has-text("Email"), '
        'label:has-text("notification"), label:has-text("Notification"), '
        'span:has-text("email"), span:has-text("notify"), '
        'p:has-text("email will be sent"), mat-label:has-text("email")'
    )
    _p(f"\n  Labels mentioning email/notification: {len(email_labels)}")
    for lbl in email_labels:
        _p(f"    Label: {lbl.inner_text().strip()[:100]}")

    shot(page, "create_form_details")


def fill_test_user(page):
    """Fill in a test user to observe the email notification behavior."""
    _p("\n--- Step 4: Fill Test User Data ---")

    # Find name field and fill
    name_selectors = [
        'input[formcontrolname="name"]', 'input[formcontrolname="firstName"]',
        'input[placeholder*="Name"]', 'input[placeholder*="name"]',
        'input[name="name"]',
    ]
    for sel in name_selectors:
        try:
            el = page.wait_for_selector(sel, timeout=2_000)
            if el and el.is_visible():
                el.fill("Test User STECO3464")
                _p(f"  Filled name field: {sel}")
                break
        except PwTimeout:
            continue

    # Find email field and fill
    email_selectors = [
        'input[formcontrolname="email"]', 'input[type="email"]',
        'input[placeholder*="Email"]', 'input[placeholder*="email"]',
        'input[name="email"]',
    ]
    for sel in email_selectors:
        try:
            el = page.wait_for_selector(sel, timeout=2_000)
            if el and el.is_visible():
                el.fill("test.steco3464@wbdcontractor.com")
                _p(f"  Filled email field: {sel}")
                break
        except PwTimeout:
            continue

    # Find role selector
    role_selectors = [
        'mat-select[formcontrolname="role"]', 'select[name="role"]',
        '[formcontrolname="role"]', 'mat-select',
    ]
    for sel in role_selectors:
        try:
            el = page.wait_for_selector(sel, timeout=2_000)
            if el and el.is_visible():
                _p(f"  Found role selector: {sel}")
                el.click()
                page.wait_for_timeout(1000)
                shot(page, "role_dropdown_open")

                # Select first option
                options = page.query_selector_all('mat-option, option, [role="option"]')
                _p(f"  Role options: {len(options)}")
                for opt in options:
                    _p(f"    Option: {opt.inner_text().strip()}")

                # Click first non-empty option
                if options:
                    options[0].click()
                    page.wait_for_timeout(500)

                break
        except PwTimeout:
            continue

    page.wait_for_timeout(1000)
    shot(page, "form_filled")


def check_submit_behavior(page):
    """Look at the submit/save button and any email notification indicators."""
    _p("\n--- Step 5: Check Submit / Save Button ---")

    submit_selectors = [
        'button:has-text("Save")', 'button:has-text("Submit")',
        'button:has-text("Create")', 'button:has-text("Add")',
        'button[type="submit"]',
    ]

    for sel in submit_selectors:
        try:
            btn = page.wait_for_selector(sel, timeout=2_000)
            if btn and btn.is_visible():
                text = btn.inner_text().strip()
                _p(f"  Found submit button: '{text}'")
                shot(page, "submit_button_visible")
                # DO NOT actually click submit to avoid creating real users
                _p("  (Not clicking submit to avoid creating a real test user)")
                break
        except PwTimeout:
            continue

    # Take final screenshot of the complete form
    shot(page, "final_form_state")


def close_dialog(page):
    """Close the create dialog."""
    _p("\n--- Step 6: Close Dialog ---")
    page.keyboard.press("Escape")
    page.wait_for_timeout(1000)

    # Also try clicking X/Cancel
    close_selectors = [
        'button:has-text("Cancel")', 'button:has-text("Close")',
        '.mat-dialog-close', '[mat-dialog-close]',
        'button[aria-label="Close"]',
    ]
    for sel in close_selectors:
        try:
            btn = page.wait_for_selector(sel, timeout=1_000)
            if btn and btn.is_visible():
                btn.click()
                break
        except PwTimeout:
            continue

    page.wait_for_timeout(1000)
    shot(page, "dialog_closed")


def check_permissions_tab(page):
    """Check the Permissions (read only) tab."""
    _p("\n--- Step 7: Check Permissions Tab ---")
    try:
        perm_tab = page.wait_for_selector(
            'a:has-text("Permissions"), button:has-text("Permissions"), '
            '[role="tab"]:has-text("Permissions")',
            timeout=3_000,
        )
        if perm_tab and perm_tab.is_visible():
            perm_tab.click()
            page.wait_for_timeout(2000)
            shot(page, "permissions_tab")
            _p("  Permissions tab captured.")
    except PwTimeout:
        _p("  Permissions tab not found.")


def main():
    _p("""
+----------------------------------------------------------+
|  STECO-3464: Email user when CSC account is created      |
|  Environment: STAGE                                      |
|  Testing: User Management > Create User flow             |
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

            test_user_management_page(page)
            created = test_create_user_button(page)
            if created:
                explore_create_form(page)
                fill_test_user(page)
                check_submit_behavior(page)
                close_dialog(page)
            check_permissions_tab(page)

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
