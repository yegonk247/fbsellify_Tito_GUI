# Universal Vehicle Scraper — Road King (price string ONLY + FB body style mapping)
# - Uses ONE fixed output folder (no timestamp subfolders)
# - Exports price ONLY as a **string of digits** (plus price_raw for debug)
# - Maps body_type values to match Facebook's accepted list

from __future__ import annotations

import argparse, contextlib, json, os, re, sys, time, traceback
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse

import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from selenium.common.exceptions import TimeoutException
from datetime import datetime


# ----------- utils: stdout encoding -----------
with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8")

# ----------- helpers: folders + price -----------
import shutil

# Facebook body style options (as shown in your screenshot)
FB_BODY_CHOICES = [
    "Coupe", "Truck", "Sedan", "Hatchback", "SUV",
    "Convertible", "Wagon", "Minivan", "Small Car", "Other"
]

# Keyword mapping from various site/body text to FB choices
FB_BODY_MAP: Dict[str, str] = {
    # Truck
    "pickup": "Truck", "pickup truck": "Truck", "truck": "Truck", "crew cab": "Truck",
    "double cab": "Truck", "quad cab": "Truck", "supercrew": "Truck", "super cab": "Truck",
    "king cab": "Truck", "chassis cab": "Truck", "cab & chassis": "Truck", "cab-chassis": "Truck",

    # Minivan / Van (FB only has Minivan, so we fold vans into Minivan)
    "minivan": "Minivan", "mini-van": "Minivan", "mpv": "Minivan", "van": "Minivan",
    "cargo van": "Minivan", "passenger van": "Minivan", "sprinter": "Minivan",
    "promaster": "Minivan", "transit": "Minivan", "nv200": "Minivan", "express van": "Minivan",

    # SUV
    "suv": "SUV", "crossover": "SUV", "cross over": "SUV", "sport utility": "SUV",
    "sport-utility": "SUV", "sport activity vehicle": "SUV",

    # Sedan
    "sedan": "Sedan", "saloon": "Sedan",

    # Hatchback
    "hatchback": "Hatchback", "liftback": "Hatchback", "fastback": "Hatchback",

    # Wagon
    "wagon": "Wagon", "estate": "Wagon", "shooting brake": "Wagon",

    # Convertible
    "convertible": "Convertible", "cabrio": "Convertible", "cabriolet": "Convertible",
    "roadster": "Convertible", "targa": "Convertible", "spyder": "Convertible", "spider": "Convertible",

    # Coupe
    "coupe": "Coupe", "2dr": "Coupe", "2-door": "Coupe", "two-door": "Coupe",

    # Small Car (heuristics)
    "subcompact": "Small Car", "compact": "Small Car", "microcar": "Small Car",
    "city car": "Small Car", "mini car": "Small Car", "small car": "Small Car",
}

SMALL_CAR_MODEL_HINTS = [
    # common small-car model names for heuristic fallback
    "spark", "yaris", "rio", "fit", "versa", "mirage", "fiesta", "accent", "sonic", "mini ",
]

def map_to_fb_body(texts: List[str]) -> str:
    """Map any of the provided text snippets to one of FB_BODY_CHOICES.
    Returns "" if no confident match (caller may set "Other")."""
    blob = " ".join([t for t in texts if t]).lower()
    # strong keyword match first (longer phrases first)
    for key in sorted(FB_BODY_MAP.keys(), key=lambda s: len(s), reverse=True):
        if key in blob:
            return FB_BODY_MAP[key]
    # small car model name hints
    low = blob
    if any(h in low for h in SMALL_CAR_MODEL_HINTS):
        return "Small Car"
    return ""


def prepare_output_folder(run_dir: Path) -> Path:
    """Use ONE fixed output folder.
    - ensure vehicle_images/ exists
    - clear vehicle_images/
    - remove old *.json (except posted_ids.json)
    """
    img_dir = run_dir / "vehicle_images"
    run_dir.mkdir(parents=True, exist_ok=True)
    if img_dir.exists():
        shutil.rmtree(img_dir, ignore_errors=True)
    img_dir.mkdir(parents=True, exist_ok=True)
    for p in run_dir.glob("*.json"):
        if p.name.lower() != "posted_ids.json":
            with contextlib.suppress(Exception):
                p.unlink()
    return run_dir


def normalize_price_to_int(raw) -> int | None:
    """Convert messy price text/number to an int dollars.
    '$12,345.00' -> 12345, '12.345,00' -> 12345, '199/mo' -> 199
    """
    if raw is None:
        return None
    s = str(raw).strip()
    m = re.search(r'(\d[\d\s,\.]*)', s)
    if not m:
        return None
    num = m.group(1).replace(' ', '')
    # treat comma as thousands; drop decimals
    num = num.replace(',', '')
    if '.' in num:
        num = num.split('.', 1)[0]
    if ',' in num:  # safety
        num = num.split(',', 1)[0]
    digits = re.sub(r'\D', '', num)
    if not digits or len(digits) > 9:
        return None
    return int(digits)


def price_fields(price_text):
    """Return the price fields expected by the poster (string + raw)."""
    n = normalize_price_to_int(price_text)
    return {
        "price": str(n) if n is not None else "",  # string for poster
        "price_raw": str(price_text or ""),        # original scraped text
    }


def sanitize_folder_name(name: str, max_len: int = 60) -> str:
    safe = (name or 'vehicle').replace('/', '-').replace('\\\n', '-')
    safe = ''.join(ch for ch in safe if ch.isalnum() or ch in [' ', '.', '-', '_'])
    return (safe.strip().replace(' ', '_'))[:max_len] or f'vehicle_{int(time.time())}'


def vin_last6(v: str) -> str:
    v = re.sub(r'[^A-Za-z0-9]', '', v or '')
    return v[-6:] if len(v) >= 6 else (v or '')

# ----------- CLI -----------
parser = argparse.ArgumentParser(description="Road King Inventory Scraper (price string only + FB body mapping)")
parser.add_argument('output_dir', nargs='?', default=os.path.join(os.getcwd(), "out"),
                    help='Folder to write results into (no subfolder will be created)')
parser.add_argument('--dealer', default='RoadKing')
parser.add_argument('--pages', type=int, default=4)
parser.add_argument('--headless', action='store_true')
parser.add_argument('--win-width', type=int, default=800)
parser.add_argument('--win-height', type=int, default=600)
parser.add_argument('--chrome-args', nargs='*', default=[])
parser.add_argument('--start-url', default='https://www.roadkingautosalesfl.com/inventory/')
parser.add_argument('--config', default=None)
args = parser.parse_args()

RUN_DIR = Path(args.output_dir).expanduser().resolve()
prepare_output_folder(RUN_DIR)
OUTPUT_FILE = RUN_DIR / f"{args.dealer}_inventory.json"
IMAGE_ROOT  = RUN_DIR / "vehicle_images"

print(f"[i] Using output: {RUN_DIR}")

opts = Options()
opts.add_argument(f"--window-size={args.win_width},{args.win_height}")
opts.add_argument("--window-position=0,0")
for a in args.chrome_args:
    opts.add_argument(a)
if args.headless:
    opts.add_argument("--headless=new")

driver = webdriver.Chrome(options=opts)
with contextlib.suppress(Exception):
    driver.set_window_size(args.win_width, args.win_height)
    driver.set_window_position(0, 0)
wait = WebDriverWait(driver, 15)

CFG: Dict[str, Any] = {
    "list": {
        "card": "div.dws-vehicle-item-container, div.vehicle-col",
        "link_in_card": ".vehicle-title-container a"
    },
    "detail": {
        "title": ["h1", "a.vehicle-title", ".vehicle-title-container h1", "h1.page-title"],
        "price": [{"css": ".discounted-price, .vehicle-price, .price"}],
        "price_attr": [
            {"css_attr": {"selector": "meta[property='product:price:amount']", "attr": "content"}},
            {"css_attr": {"selector": "meta[property='og:price:amount']", "attr": "content"}}
        ],
        "description": "#vehicle-description, .dws-seller-notes",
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
            "doors": ["Doors", "Door"],
            "fuel_type": ["Fuel Type", "Fuel"],
            "body_type": ["Body Type", "Body"],
            "stock_number": ["Stock #", "Stock Number", "Stock"],
            "bed_length": ["Bed Length"],
            "cab": ["Cab"]
        },
        "image": {
            "selector": "img.vehicle-image, .vehicle-gallery img, .dws-img-with-popup",
            "src_attrs": ["data-base-img-url", "data-src", "src", "srcset"]
        }
    }
}


def get_cards():
    return driver.find_elements(By.CSS_SELECTOR, CFG['list']['card'])


def card_to_link(card) -> str:
    sel = CFG['list'].get('link_in_card', 'a')
    with contextlib.suppress(Exception):
        return (card.find_element(By.CSS_SELECTOR, sel).get_attribute('href') or '').strip()
    return ''


def extract_text_by_css(css: str) -> str:
    if not css:
        return ''
    with contextlib.suppress(Exception):
        return driver.find_element(By.CSS_SELECTOR, css).text.strip()
    return ''


def extract_attr_by_css(css: str, attr: str) -> str:
    if not css or not attr:
        return ''
    with contextlib.suppress(Exception):
        v = driver.find_element(By.CSS_SELECTOR, css).get_attribute(attr) or ''
        return v.strip()
    return ''


def first_non_empty(candidates: List[Dict[str, str]]) -> str:
    for c in candidates:
        if 'css' in c:
            v = extract_text_by_css(c['css'])
            if v:
                return v
        if 'css_attr' in c:
            sel = c['css_attr'].get('selector'); attr = c['css_attr'].get('attr')
            if sel and attr:
                v = extract_attr_by_css(sel, attr)
                if v:
                    return v
    return ''


def get_text_first(selectors: List[str]) -> str:
    for css in selectors:
        with contextlib.suppress(Exception):
            t = driver.find_element(By.CSS_SELECTOR, css).text.strip()
            if t:
                return t
    return ""


def _normalize_label(s: str) -> str:
    s = (s or "").strip().replace(":", "")
    s = re.sub(r"\s*/\s*", " ", s)
    s = re.sub(r"\s+", " ", s)
    return s.lower()


def _scrape_label_map() -> Dict[str, str]:
    out: Dict[str, str] = {}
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


def extract_fields(fields_by_label_cfg: Dict[str, Any]) -> Dict[str, str]:
    found = _scrape_label_map()
    out: Dict[str, str] = {}

    if isinstance(fields_by_label_cfg, dict):
        items = list(fields_by_label_cfg.items())
    elif isinstance(fields_by_label_cfg, list):
        items = []
        for it in fields_by_label_cfg:
            if isinstance(it, dict):
                items.extend(it.items())
    else:
        items = []

    for out_key, labels in items:
        labellist = labels if isinstance(labels, list) else [labels]
        val = ""
        for label in labellist:
            norm = _normalize_label(label)
            if norm in found and found[norm]:
                val = found[norm]
                break
        out[str(out_key)] = val or "N/A"
    return out


def collect_image_sources() -> List[str]:
    sel = CFG['detail']['image']['selector']
    attrs = CFG['detail']['image'].get('src_attrs', ['src'])
    els = driver.find_elements(By.CSS_SELECTOR, sel)
    urls: List[str] = []
    for el in els:
        for a in attrs:
            with contextlib.suppress(Exception):
                u = el.get_attribute(a)
                if u:
                    if a == "srcset" and "," in u:
                        u = u.split(",")[-1].strip().split(" ")[0]
                    urls.append(u)
                    break
    return urls


def download_images(urls: List[str], folder: Path, limit: int = 20) -> List[str]:
    saved: List[str] = []
    seen: set[str] = set()
    folder.mkdir(parents=True, exist_ok=True)
    for url in urls:
        if not url or url in seen:
            continue
        seen.add(url)
        with contextlib.suppress(Exception):
            r = requests.get(url, timeout=12)
            r.raise_for_status()
            ext = url.split('?')[0].split('.')[-1]
            if len(ext) > 5 or '/' in ext:
                ext = 'jpg'
            f = folder / f"img_{len(saved)+1}.{ext}"
            f.write_bytes(r.content)
            saved.append(str(f))
        if len(saved) >= limit:
            break
    return saved


def parse_page_no_from_url(url: str) -> int:
    try:
        q = parse_qs(urlparse(url).query)
        if 'page_no' in q and q['page_no']:
            return int(q['page_no'][0])
    except Exception:
        pass
    return 1


def build_url_with_page(url: str, page_no: int) -> str:
    parts = list(urlparse(url))
    q = parse_qs(parts[4]); q['page_no'] = [str(page_no)]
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
        seen: set[str] = set()

        for card in cards:
            try:
                link = card_to_link(card)
                if not link or link in seen:
                    continue
                seen.add(link)

                driver.execute_script("window.open(arguments[0]);", link)
                driver.switch_to.window(driver.window_handles[-1])

                with contextlib.suppress(TimeoutException):
                    WebDriverWait(driver, 10).until(EC.any_of(
                        EC.presence_of_element_located((By.CSS_SELECTOR, "h1, .vehicle-title, .vehicle-title-container h1, h1.page-title")),
                        EC.presence_of_element_located((By.CSS_SELECTOR, "#vehicle-description, .dws-seller-notes"))
                    ))

                title = get_text_first(CFG['detail']['title']) or "No Title"
                price_text = first_non_empty(CFG['detail']['price']) or \
                             first_non_empty(CFG['detail']['price_attr']) or 'N/A'
                desc = extract_text_by_css(CFG['detail']['description'])

                fields = extract_fields(CFG['detail']['fields_by_label'])
                fields.pop('price', None)

                # Map body type to FB choices using any available text
                body_fb = map_to_fb_body([
                    fields.get('body_type', ''),
                    fields.get('make_model', ''),
                    title,
                    desc,
                ])
                fields['body_type'] = body_fb or 'Other'

                vin6 = vin_last6(fields.get('vin', ''))
                suffix = f"_{vin6}" if vin6 else f"_{int(time.time())}"
                folder_name = sanitize_folder_name(f"{title}{suffix}")
                img_dir = IMAGE_ROOT / folder_name
                images = download_images(collect_image_sources(), img_dir, limit=20)

                pf = price_fields(price_text)

                record = {
                    **fields,
                    "title": title,
                    **pf,
                    "link": link,
                    "description": desc,
                    "images": images,
                    "image_folder": str(img_dir),
                }
                all_vehicles.append(record)
                shown_price = pf.get("price") or pf.get("price_raw")
                print(f"[+] Saved: {title} | VIN: {fields.get('vin','N/A')} | {shown_price} | {len(images)} img")

            except Exception as e:
                print(f"[x] Error on vehicle: {e}")
                traceback.print_exc()
            finally:
                with contextlib.suppress(Exception):
                    if len(driver.window_handles) > 1:
                        driver.close()
                with contextlib.suppress(Exception):
                    driver.switch_to.window(list_handle)

    scraped = 0
    cap = max(1, int(args.pages))
    while scraped < cap:
        scraped += 1
        print(f"[i] Processing page {scraped} (URL pagination mode)")
        process_current_list_page()

        current_url = driver.current_url
        cur_no = parse_page_no_from_url(current_url)
        if cur_no == 1:
            with contextlib.suppress(Exception):
                cur_txt = driver.find_element(
                    By.XPATH,
                    "//nav[contains(@class,'pagination-wrapper')]//ul[contains(@class,'pagination-list')]//span[@aria-current='page' or contains(@class,'current') or contains(@class,'is-current')]"
                ).text.strip()
                if cur_txt:
                    n = int(re.sub(r'[^0-9]', '', cur_txt)) or 1
                    cur_no = max(1, n)

        next_no = cur_no + 1
        href = find_href_for_page(next_no)
        target = href or build_url_with_page(current_url, next_no)

        before = driver.page_source
        driver.get(target)
        time.sleep(1.0)
        after = driver.page_source
        if (href is None) and (len(after) == len(before)):
            print("[i] No next button or next page link found; stopping.")
            break

    for v in all_vehicles:
        n = normalize_price_to_int(v.get("price") or v.get("price_raw"))
        v["price"] = str(n) if n is not None else ""
        if v.get('body_type') not in FB_BODY_CHOICES:
            v['body_type'] = 'Other'

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(all_vehicles, f, indent=2, ensure_ascii=False)
    print(f"[OK] Scraping complete! {len(all_vehicles)} vehicles saved to {OUTPUT_FILE}")

finally:
    with contextlib.suppress(Exception):
        driver.quit()
