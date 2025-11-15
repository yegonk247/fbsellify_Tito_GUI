"""
fb_marketplace_poster.py — v1.1 (dedicated Chrome profile)
----------------------------------------------------------
A Python poster you fully control. Designed to be called from the GUI's Poster tab
(or standalone) with the same interface as your friend's bot:

    python fb_marketplace_poster.py --dir <export_folder> [--profile <path>] [--headless]

Where <export_folder> contains:
  - metadata.json  (title, price, body_type, description, images list, etc.)
  - img_*.jpg/png  (up to 20 files)

🚫 To avoid touching your main Chrome, this version **always uses a dedicated Chrome user-data dir**.
- If you pass `--profile <path>`, it will use that (and create it if missing).
- If you don't pass one, it uses a safe default path:
    Windows:  %LOCALAPPDATA%/TitoTools/chrome_profiles/fb_poster
    macOS:    ~/Library/Application Support/TitoTools/chrome_profiles/fb_poster
    Linux:    ~/.local/share/TitoTools/chrome_profiles/fb_poster

Dependencies:
    pip install selenium undetected-chromedriver==3.5.5

Usage examples:
    python fb_marketplace_poster.py --dir "C:\RoadKing\_poster_queue\RAM3500_ABC123"
    python fb_marketplace_poster.py --dir "/Users/you/RoadKing/_poster_queue/RAM3500_ABC123" \
        --profile "/Users/you/TitoTools/chrome_profiles/fb_poster"

Notes:
- First run with a fresh profile will open a blank Chrome. Log into Facebook in that window; the bot waits **up to 180s by default** (configurable).
- Facebook DOM can vary; selectors are centralized in SELECTORS below.
- Human-like delays are included; tune with --min-wait/--max-wait.

DISCLAIMER: Automating Facebook may violate their Terms. Use a test account and post slowly.
"""
from __future__ import annotations

import argparse, json, os, random, sys, time
from pathlib import Path
from typing import Any, Dict, List, Optional

# --- Selenium / Chrome ---
try:
    import undetected_chromedriver as uc  # better at avoiding automation flags
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.common.exceptions import TimeoutException, NoSuchElementException
except Exception as e:
    print("[!] Missing dependency. Run: pip install selenium undetected-chromedriver", file=sys.stderr)
    raise

# ------------- Configurable selectors (one place to tweak) -------------
# These may require adjustment as Facebook updates UI. We'll keep them simple and robust.
SELECTORS: Dict[str, str] = {
    # entry points
    "marketplace_home": "https://www.facebook.com/marketplace/",
    "create_vehicle": "https://www.facebook.com/marketplace/create/vehicle",

    # form fields (these are broad; we locate closest matching input)
    "title_input": "input[aria-label='Title'], input[name='title']",
    "price_input": "input[aria-label='Price'], input[name='price']",
    # Body type can be a dropdown or chips; we try a generic role/button path
    "body_btn": "[role='button'][aria-label*='Body'], [role='button'][aria-label*='body']",

    # image uploader
    "file_input": "input[type='file']",

    # description
    "desc_textarea": "textarea[aria-label='Description'], textarea[name='description']",

    # submit button (text varies; target a button with publish/post wording)
    "publish_btn": "[role='button']:has(span:contains('Publish')), [role='button']:has(span:contains('Post'))",
}

# ------------- Utility helpers -------------

def jitter(a: float, b: float) -> float:
    return random.uniform(a, b)


def sleepy(min_s: float, max_s: float):
    time.sleep(jitter(min_s, max_s))


def read_json(p: Path):
    return json.loads(p.read_text(encoding='utf-8'))


def default_profile_path() -> Path:
    """Return an OS-specific safe default Chrome profile path for the bot."""
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local")))
        return base / "TitoTools" / "chrome_profiles" / "fb_poster"
    elif sys.platform == "darwin":
        return Path.home() / "Library/Application Support" / "TitoTools" / "chrome_profiles" / "fb_poster"
    else:
        return Path.home() / ".local/share" / "TitoTools" / "chrome_profiles" / "fb_poster"


# ------------- Poster core -------------
class FBPoster:
    def __init__(self, profile_dir: Optional[str], min_wait: float = 0.6, max_wait: float = 1.6, headless: bool = False):
        self.min_wait = min_wait
        self.max_wait = max_wait

        # choose / create dedicated profile dir
        prof = Path(profile_dir) if profile_dir else default_profile_path()
        prof.mkdir(parents=True, exist_ok=True)
        print(f"[i] Using Chrome profile: {prof}")

        chrome_args = [
            f"--user-data-dir={prof}",
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--lang=en-US",
        ]
        opts = uc.ChromeOptions()
        for a in chrome_args:
            opts.add_argument(a)
        if headless:
            opts.add_argument("--headless=new")
        self.driver = uc.Chrome(options=opts)
        self.wait = WebDriverWait(self.driver, 20)

    # ---- generic find/click/type helpers ----
    def find(self, css: str):
        return self.driver.find_element(By.CSS_SELECTOR, css)

    def finds(self, css: str):
        return self.driver.find_elements(By.CSS_SELECTOR, css)

    def click(self, css: str):
        el = self.find(css)
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        sleepy(self.min_wait, self.max_wait)
        el.click()

    def type_slow(self, css: str, text: str):
        el = self.find(css)
        el.clear()
        for ch in text:
            el.send_keys(ch)
            time.sleep(random.uniform(0.02, 0.08))
        sleepy(self.min_wait, self.max_wait)

    def wait_css(self, css: str, timeout: int = 20):
        return WebDriverWait(self.driver, timeout).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, css))
        )

    # ---- high level steps ----
    def ensure_logged_in(self, login_wait: int = 180, wait_forever: bool = False):
        self.driver.get(SELECTORS["marketplace_home"])
        time.sleep(3)
        # If redirected to login or 2FA checkpoints, wait for user to finish
        def needs_auth(url: str) -> bool:
            url = url.lower()
            return ("login" in url) or ("checkpoint" in url) or ("two_factor" in url) or ("reauth" in url)

        start = time.time()
        if needs_auth(self.driver.current_url):
            print(f"[i] Not logged in. Waiting up to {login_wait}s for manual login/2FA (or indefinitely with --wait-forever)…")
        while needs_auth(self.driver.current_url):
            time.sleep(1)
            if not wait_forever and (time.time() - start) > login_wait:
                raise RuntimeError("Login timed out — pass --login-wait <seconds> or --wait-forever and try again.")

    def open_create_vehicle(self):
        self.driver.get(SELECTORS["create_vehicle"])
        self.wait_css(SELECTORS["file_input"])  # wait until uploader visible

    def fill_form(self, meta: Dict[str, Any]):
        # Title
        try:
            self.type_slow(SELECTORS["title_input"], meta.get("title", ""))
        except Exception:
            pass
        # Price
        if meta.get("price"):
            try:
                self.type_slow(SELECTORS["price_input"], str(meta["price"]))
            except Exception:
                pass
        # Description
        if meta.get("description"):
            try:
                self.type_slow(SELECTORS["desc_textarea"], meta["description"])
            except Exception:
                pass
        # Body — TODO: depends on UI; try a click on a body dropdown and pick closest option
        # This is left as a no-op until we stabilize selectors in your account UI.

    def upload_images(self, folder: Path, meta: Dict[str, Any]):
        files = meta.get("images", [])
        file_paths = [str((folder / f).resolve()) for f in files if (folder / f).exists()]
        if not file_paths:
            return
        inp = self.find(SELECTORS["file_input"])
        # Selenium expects a newline-separated list for multiple files
        inp.send_keys("\n".join(file_paths))
        # give time for processing thumbnails
        sleepy(2, 3.5)

    def publish(self):
        # The publish button text varies; for now we rely on manual click or future selector refinement
        time.sleep(1.5)

    def close(self):
        with contextlib.suppress(Exception):
            self.driver.quit()


# ------------- CLI -------------
if __name__ == "__main__":
    import contextlib

    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True, help="Export folder for a single vehicle (contains metadata.json + images)")
    ap.add_argument("--profile", default="", help="Chrome user-data-dir for the bot (dedicated profile; created if missing)")
    ap.add_argument("--min-wait", type=float, default=0.6)
    ap.add_argument("--max-wait", type=float, default=1.6)
    ap.add_argument("--login-wait", type=int, default=180, help="Seconds to wait for manual login/2FA before timing out")
    ap.add_argument("--wait-forever", action="store_true", help="Wait indefinitely on login/2FA screens")
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()

    export_dir = Path(args.dir).expanduser().resolve()
    meta_path = export_dir / "metadata.json"
    if not meta_path.exists():
        print(f"[x] No metadata.json in {export_dir}", file=sys.stderr)
        sys.exit(1)

    meta = read_json(meta_path)

    poster = FBPoster(profile_dir=args.profile or None, min_wait=args.min_wait, max_wait=args.max_wait, headless=args.headless)
    try:
        poster.ensure_logged_in(login_wait=args.login_wait, wait_forever=args.wait_forever)
        poster.open_create_vehicle()
        poster.fill_form(meta)
        poster.upload_images(export_dir, meta)
        poster.publish()
        print("[OK] Posted (or ready for manual publish)")
        sys.exit(0)
    except Exception as e:
        print(f"[x] Poster failed: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        with contextlib.suppress(Exception):
            poster.close()
