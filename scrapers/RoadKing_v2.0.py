# RoadKing_v2.0.py — OG JSON compatible + FB-safe images + description
# Outputs ONE file: <output_dir>/<dealer>_inventory.json (root-level array)
# Record keys:
#   title, price, link, vin, mileage, engine, drivetrain, transmission,
#   trim, stock_number, exterior_color, interior_color, images[], image_folder,
#   last_seen, description
# Plus aliases for poster compatibility:
#   vehicle_description, about, notes, trime, vehiclepath
#
# Notes:
# - Paths in JSON are absolute Windows-style (backslashes).
# - price is a display string like "$52,995".
# - Images are re-encoded to JPEG ≤ ~9.5MB to satisfy Facebook's uploader.

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from selenium.common.exceptions import TimeoutException
from urllib.parse import urljoin


# Pillow is optional; if present we will re-encode images to JPEG
try:
    from PIL import Image
    HAVE_PIL = True
except Exception:
    HAVE_PIL = False

# ---------- console encoding ----------
with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8")

# ---------- HTTP headers (prefer non-AVIF) ----------
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    # Ask servers for jpeg/png/webp, avoid avif to reduce re-encode surprises
    "Accept": "image/jpeg,image/png,image/webp,*/*;q=0.8",
}

# ---------- helpers ----------
def winpath(p) -> str:
    """Absolute Windows-style path (what the poster expects)."""
    try:
        return str(Path(p).resolve())
    except Exception:
        return str(p)

def sanitize_folder_name(name: str, max_len: int = 60) -> str:
    s = (name or "vehicle").strip().replace("/", "-").replace("\\", "-")
    s = "".join(ch for ch in s if ch.isalnum() or ch in (" ", ".", "-", "_")).strip()
    s = s.replace(" ", "_")
    return (s or f"vehicle_{int(time.time())}")[:max_len]

def vin_last6(v: str) -> str:
    v = re.sub(r"[^A-Za-z0-9]", "", v or "")
    return v[-6:] if len(v) >= 6 else v

def unique_dir(base: Path, preferred: str) -> Path:
    """Create a unique subfolder under base; append _2, _3 if needed."""
    base.mkdir(parents=True, exist_ok=True)
    name = sanitize_folder_name(preferred)
    p = base / name
    if not p.exists():
        return p
    for i in range(2, 9999):
        cand = base / f"{name}_{i}"
        if not cand.exists():
            return cand
    return base / f"{name}_{int(time.time())}"

def unique_file_path(folder: Path, filename: str) -> Path:
    p = folder / filename
    if not p.exists():
        return p
    stem, ext = p.stem, p.suffix
    for i in range(2, 9999):
        cand = folder / f"{stem}_{i}{ext}"
        if not cand.exists():
            return cand
    return folder / f"{stem}_{int(time.time())}{ext}"



def format_price_str(s: str) -> str:
    """
    Robustly parse a price string and format as '$#,###'.
    Handles '52995.00', '$52,995', '52.995,00', dotted thousand groups, etc.
    """
    if not s:
        return ""
    m = re.search(r'(\d[\d\.\, ]*)', str(s))
    if not m:
        return str(s).strip()

    num = m.group(1).strip().replace(" ", "")

    if "," in num and "." in num:
        last_comma = num.rfind(",")
        last_dot   = num.rfind(".")
        if last_comma > last_dot:
            # comma is decimal -> strip thousand dots; drop decimals
            num = num.replace(".", "")
            num = num.split(",", 1)[0]
        else:
            # dot is decimal -> strip thousand commas; drop decimals
            num = num.replace(",", "")
            num = num.split(".", 1)[0]
    else:
        # only one (or none)
        num = num.replace(",", "")
        if "." in num:
            parts = num.split(".")
            # If last part isn't a 3-digit thousand group, treat as decimal
            if len(parts[-1]) != 3:
                num = parts[0]
            else:
                num = "".join(parts)

    digits = re.sub(r"\D", "", num)
    if not digits:
        return str(s).strip()

    val = int(digits)
    return f"${val:,}"

def to_fb_safe_jpeg(raw: bytes,
                    max_side: int = 2048,
                    target_max: int = 9_500_000) -> bytes:
    """
    Convert any image bytes to a Facebook-safe JPEG under ~9.5MB.
    - Converts to RGB
    - Downscales if needed (max dimension = max_side)
    - Quality loop to stay below target_max
    """
    if not HAVE_PIL:
        return raw

    im = Image.open(BytesIO(raw))
    if getattr(im, "is_animated", False):
        im = im.convert("RGB")
    else:
        im = im.convert("RGB") if im.mode not in ("RGB", "L") else im

    w, h = im.size
    scale = min(1.0, max_side / max(w, h))
    if scale < 1.0:
        im = im.resize((int(w * scale), int(h * scale)), Image.LANCZOS)

    q = 88
    for _ in range(7):
        buf = BytesIO()
        im.save(buf, format="JPEG", quality=q, optimize=True, progressive=True)
        b = buf.getvalue()
        if len(b) <= target_max:
            return b
        q = max(60, q - 6)

    # last-chance shrink
    w, h = im.size
    im = im.resize((int(w * 0.85), int(h * 0.85)), Image.LANCZOS)
    buf = BytesIO()
    im.save(buf, format="JPEG", quality=72, optimize=True, progressive=True)
    return buf.getvalue()

# ---------- CLI ----------
ap = argparse.ArgumentParser(description="Road King inventory scraper (OG JSON output)")
ap.add_argument("output_dir", nargs="?", default=os.path.join(os.getcwd(), "RoadKing"),
                help="Output folder (images + JSON)")
ap.add_argument("--dealer", default="RoadKing")
ap.add_argument("--pages", type=int, default=2)
ap.add_argument("--headless", action="store_true")
ap.add_argument("--win-width", type=int, default=800)
ap.add_argument("--win-height", type=int, default=600)
ap.add_argument("--start-url", default="https://www.roadkingautosalesfl.com/inventory/")
args = ap.parse_args()

RUN_DIR = Path(args.output_dir).expanduser().resolve()
(RUN_DIR / "vehicle_images").mkdir(parents=True, exist_ok=True)
OUTPUT_JSON = RUN_DIR / f"{args.dealer}_inventory.json"
IMG_ROOT = RUN_DIR / "vehicle_images"

# ---------- browser ----------
opts = Options()
opts.add_argument("--disable-blink-features=AutomationControlled")
opts.add_argument("--no-first-run")
opts.add_argument("--no-default-browser-check")
if args.headless:
    opts.add_argument("--headless=new")
driver = webdriver.Chrome(options=opts)
with contextlib.suppress(Exception):
    driver.set_window_size(args.win_width, args.win_height)
    driver.set_window_position(0, 0)
wait = WebDriverWait(driver, 15)

# ---------- site config ----------
CFG: Dict[str, Any] = {
    "list": {
        "card": "div.dws-vehicle-item-container, div.vehicle-col, .inventory-item, .vehicle-card",
        "link_in_card": "a[href*='/vehicle/'], .vehicle-title-container a, .vehicle-title a",
    },
    "detail": {
        "title": [
            "h1.page-title",
            ".vehicle-title-container h1",
            ".vehicle-title h1",
            "h1",
        ],
        "price": [
            {"css": ".discounted-price"},
            {"css": ".vehicle-price"},
            {"css": ".price"},
        ],
        "price_attr": [
            {"css_attr": {"selector": "meta[property='product:price:amount']", "attr": "content"}},
            {"css_attr": {"selector": "meta[property='og:price:amount']", "attr": "content"}},
        ],
        "description": "#vehicle-description, .vehicle-description, .dws-seller-notes, .seller-notes",
        "fields_by_label": {
            "year": ["Year"],
            "make_model": ["Make/Model", "Make / Model", "Model", "Make and Model"],
            "engine": ["Engine"],
            "transmission": ["Transmission"],
            "drivetrain": ["Drivetrain"],
            "mileage": ["Mileage"],
            "exterior_color": ["Exterior Color", "Exterior"],
            "interior_color": ["Interior Color", "Interior"],
            "vin": ["VIN"],
            "trim": ["Trim"],
            "stock_number": ["Stock #", "Stock Number", "Stock"],
        },
        "image": {
            "selector": "img.vehicle-image, .vehicle-gallery img, .dws-img-with-popup, img",
            "src_attrs": ["data-base-img-url", "data-src", "srcset", "src"],
        },
    },
}

# ---------- DOM helpers ----------
def get_cards():
    return driver.find_elements(By.CSS_SELECTOR, CFG["list"]["card"])

def card_to_link(card) -> str:
    sel = CFG["list"].get("link_in_card", "a")
    with contextlib.suppress(Exception):
        return (card.find_element(By.CSS_SELECTOR, sel).get_attribute("href") or "").strip()
    return ""

def get_text(css: str) -> str:
    if not css:
        return ""
    with contextlib.suppress(Exception):
        return driver.find_element(By.CSS_SELECTOR, css).text.strip()
    return ""

def get_attr(css: str, attr: str) -> str:
    if not css or not attr:
        return ""
    with contextlib.suppress(Exception):
        v = driver.find_element(By.CSS_SELECTOR, css).get_attribute(attr) or ""
        return v.strip()
    return ""

def first_text(selectors: List[str]) -> str:
    for css in selectors:
        t = get_text(css)
        if t:
            return t
    return ""

def first_non_empty(cands: List[Dict[str, str]]) -> str:
    for c in cands:
        if "css" in c:
            v = get_text(c["css"])
            if v:
                return v
        if "css_attr" in c:
            sel = c["css_attr"].get("selector")
            attr = c["css_attr"].get("attr")
            if sel and attr:
                v = get_attr(sel, attr)
                if v:
                    return v
    return ""

def _normalize_label(s: str) -> str:
    s = (s or "").strip().replace(":", "")
    s = re.sub(r"\s*/\s*", " ", s)
    s = re.sub(r"\s+", " ", s)
    return s.lower()

def _scrape_label_map() -> Dict[str, str]:
    out: Dict[str, str] = {}
    # list formats: <li><strong>Label:</strong> Value</li>
    lis = driver.find_elements(By.XPATH, "//li[strong]")
    for li in lis:
        with contextlib.suppress(Exception):
            strong = li.find_element(By.TAG_NAME, "strong").text
            if not strong:
                continue
            lab = _normalize_label(strong)
            val = li.text.replace(strong, "").replace(":", "").strip()
            if lab and val:
                out[lab] = val
    # generic span pairs
    spans = driver.find_elements(By.XPATH, "//span[following-sibling::span]")
    for sp in spans:
        with contextlib.suppress(Exception):
            lab = _normalize_label(sp.text)
            sib = sp.find_elements(By.XPATH, "following-sibling::span")
            if lab and sib:
                val = sib[0].text.strip()
                if val and lab not in out:
                    out[lab] = val
    return out

def extract_fields(fields_by_label_cfg: Dict[str, List[str]]) -> Dict[str, str]:
    found = _scrape_label_map()
    out: Dict[str, str] = {}
    for out_key, labels in fields_by_label_cfg.items():
        labellist = labels if isinstance(labels, list) else [labels]
        val = ""
        for label in labellist:
            norm = _normalize_label(label)
            if norm in found and found[norm]:
                val = found[norm]
                break
        out[str(out_key)] = val or ""
    return out
URL_SKIP_PAT = re.compile(
    r"(logo|placeholder|watermark|icon|sprite|badge|favicon|google|translate|thumb|thumbnail|og:image|opengraph)",
    re.I,
)

def parse_srcset(srcset: str) -> str:
    """Pick the largest URL from a srcset string."""
    best_url = ""
    best_w = -1
    for part in (srcset or "").split(","):
        p = part.strip()
        if not p:
            continue
        bits = p.split()
        url = bits[0]
        w = 0
        if len(bits) > 1 and bits[1].endswith("w"):
            with contextlib.suppress(Exception):
                w = int(re.sub(r"\D", "", bits[1]))
        elif len(bits) > 1 and bits[1].endswith("x"):
            # approximate density to width
            with contextlib.suppress(Exception):
                w = int(float(bits[1][:-1]) * 1000)
        if w >= best_w:
            best_w = w
            best_url = url
    return best_url

# ---------- gallery ----------
def collect_image_sources(min_w: int = 400, min_h: int = 300) -> List[str]:
    """
    Return only real gallery photos:
    - choose largest candidate from srcset
    - skip logos/placeholders/svg/google/translate/etc.
    - require naturalWidth/naturalHeight >= thresholds
    """
    sel = ".vehicle-gallery img, .gallery img, .dws-vehicle-images img, .vehicle-images img, img"
    els = driver.find_elements(By.CSS_SELECTOR, sel)

    urls: List[str] = []
    seen: set[str] = set()

    for el in els:
        # 1) pick best URL for this element
        u = ""
        for a in ("data-base-img-url", "data-src"):
            with contextlib.suppress(Exception):
                u = el.get_attribute(a) or ""
            if u:
                break

        if not u:
            with contextlib.suppress(Exception):
                ss = el.get_attribute("srcset") or ""
            if ss:
                u = parse_srcset(ss)

        if not u:
            with contextlib.suppress(Exception):
                u = el.get_attribute("currentSrc") or el.get_attribute("src") or ""

        u = (u or "").strip()
        if not u:
            continue

        # 2) normalize relative -> absolute
        u = urljoin(driver.current_url, u)

        # 3) filter out obvious non-photos
        if (
            URL_SKIP_PAT.search(u)
            or u.lower().endswith(".svg")
            or u.startswith("data:")
        ):
            continue

        # 4) dimension filter using natural size
        try:
            nw = int(driver.execute_script("return arguments[0].naturalWidth||0;", el))
            nh = int(driver.execute_script("return arguments[0].naturalHeight||0;", el))
        except Exception:
            nw = nh = 0

        if nw and nh:
            if nw < min_w or nh < min_h:
                continue

        # 5) de-dup on URL without query
        key = u.split("?", 1)[0]
        if key in seen:
            continue
        seen.add(key)
        urls.append(u)

    return urls


def download_images(urls: List[str], folder: Path, limit: int = 20) -> List[str]:
    saved: List[str] = []
    seen: set[str] = set()
    folder.mkdir(parents=True, exist_ok=True)

    for url in urls:
        if not url or url in seen:
            continue
        seen.add(url)

        try:
            r = requests.get(url, headers=HEADERS, timeout=25)
            r.raise_for_status()
            raw = r.content

            # Normalize to FB-safe JPEG when Pillow is available
            ext = "jpg"
            if HAVE_PIL:
                raw = to_fb_safe_jpeg(raw)
            else:
                if len(raw) > 9_500_000:
                    continue  # skip too large if we can't transcode
                ctype = (r.headers.get("Content-Type") or "").lower()
                if "png" in ctype:
                    ext = "png"
                elif "webp" in ctype:
                    ext = "webp"
                else:
                    ext = "jpg"

            f = unique_file_path(folder, f"img_{len(saved)+1}.{ext}")
            f.write_bytes(raw)
            saved.append(winpath(f))

        except Exception:
            # Skip any bad/unsupported image
            pass

        if len(saved) >= limit:
            break

    return saved

# ---------- pagination ----------
def parse_page_no_from_url(url: str) -> int:
    try:
        q = parse_qs(urlparse(url).query)
        if "page_no" in q and q["page_no"]:
            return int(q["page_no"][0])
    except Exception:
        pass
    return 1

def build_url_with_page(url: str, page_no: int) -> str:
    parts = list(urlparse(url))
    q = parse_qs(parts[4])
    q["page_no"] = [str(page_no)]
    parts[4] = urlencode(q, doseq=True)
    return urlunparse(parts)

def find_href_for_page(page_no: int) -> str | None:
    links = driver.find_elements(By.CSS_SELECTOR, "nav.pagination-wrapper ul.pagination-list a[href]")
    for a in links:
        with contextlib.suppress(Exception):
            href = a.get_attribute("href") or ""
            if re.search(rf"[?&]page_no={page_no}(?:&|$)", href):
                return href
    return None

# ---------- main ----------
all_vehicles: List[Dict[str, Any]] = []

try:
    driver.get(args.start_url)
    list_handle = driver.current_window_handle

    def process_current_list_page():
        try:
            WebDriverWait(driver, 15).until(lambda d: len(get_cards()) > 0)
        except TimeoutException:
            print("[!] No cards found on this page, moving on…")
            return

        cards = get_cards()
        seen_links: set[str] = set()

        for card in cards:
            try:
                link = card_to_link(card)
                if not link or link in seen_links:
                    continue
                seen_links.add(link)

                driver.execute_script("window.open(arguments[0]);", link)
                driver.switch_to.window(driver.window_handles[-1])

                with contextlib.suppress(TimeoutException):
                    WebDriverWait(driver, 10).until(EC.any_of(
                        EC.presence_of_element_located((By.CSS_SELECTOR, "h1, .page-title, .vehicle-title-container h1")),
                        EC.presence_of_element_located((By.CSS_SELECTOR, CFG["detail"]["description"]))
                    ))

                title = first_text(CFG["detail"]["title"]) or "No Title"

                # price -> format FIRST
                price_text = first_non_empty(CFG["detail"]["price"]) or \
                             first_non_empty(CFG["detail"]["price_attr"]) or ""
                price_str = format_price_str(price_text)

                desc = get_text(CFG["detail"]["description"])
                fields = extract_fields(CFG["detail"]["fields_by_label"])

                # images
                vin6 = vin_last6(fields.get("vin", ""))
                folder_base = f"{title}_{vin6}" if vin6 else f"{title}_{int(time.time())}"
                img_dir = unique_dir(IMG_ROOT, folder_base)
                images = download_images(collect_image_sources(), img_dir, limit=20)

                # build record
                record = {
                    "title": title,
                    "price": price_str,                 # already formatted
                    "link": link,
                    "vin": fields.get("vin", ""),
                    "mileage": fields.get("mileage", ""),
                    "engine": fields.get("engine", ""),
                    "drivetrain": fields.get("drivetrain", ""),
                    "transmission": fields.get("transmission", ""),
                    "trim": fields.get("trim", "") or fields.get("make_model", ""),
                    "stock_number": fields.get("stock_number", ""),
                    "exterior_color": fields.get("exterior_color", ""),
                    "interior_color": fields.get("interior_color", ""),
                    "images": images,
                    "image_folder": winpath(img_dir),
                    "last_seen": datetime.now().isoformat(),
                    "description": (desc or "").strip(),
                }

                # --- description aliases & quirks the poster may look for ---
                clean_desc = re.sub(r"\s+", " ", record["description"]).strip()
                record["vehicle_description"] = clean_desc
                record["about"] = clean_desc
                record["notes"] = clean_desc
                record["trime"] = record.get("trim", "")
                record["vehiclepath"] = Path(img_dir).name

                all_vehicles.append(record)
                print(f"[+] Saved: {title} | VIN: {record['vin'] or 'N/A'} | {price_str} | {len(images)} img")

            except Exception as e:
                print(f"[x] Error on vehicle: {e}")
                traceback.print_exc(limit=1)
            finally:
                with contextlib.suppress(Exception):
                    if len(driver.window_handles) > 1:
                        driver.close()
                with contextlib.suppress(Exception):
                    driver.switch_to.window(list_handle)

    scraped = 0
    total = max(1, int(args.pages))
    while scraped < total:
        scraped += 1
        print(f"[i] Processing page {scraped} (URL pagination mode)")
        process_current_list_page()

        current_url = driver.current_url
        cur_no = parse_page_no_from_url(current_url)
        if cur_no == 1:
            with contextlib.suppress(Exception):
                cur_txt = driver.find_element(
                    By.XPATH,
                    "//nav[contains(@class,'pagination-wrapper')]//ul[contains(@class,'pagination-list')]"
                    "//span[@aria-current='page' or contains(@class,'current') or contains(@class,'is-current')]"
                ).text.strip()
                if cur_txt:
                    n = int(re.sub(r"[^0-9]", "", cur_txt) or "1")
                    cur_no = max(1, n)

        next_no = cur_no + 1
        href = find_href_for_page(next_no)
        target = href or build_url_with_page(current_url, next_no)

        before = driver.page_source
        driver.get(target)
        time.sleep(0.8)
        after = driver.page_source
        if (href is None) and (len(after) == len(before)):
            print("[i] No next page found; stopping.")
            break

    # write OG JSON (root-level array)
    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump(all_vehicles, f, indent=2, ensure_ascii=False)

    print(f"[OK] Scraping complete! {len(all_vehicles)} vehicles saved to {OUTPUT_JSON}")

finally:
    with contextlib.suppress(Exception):
        driver.quit()
