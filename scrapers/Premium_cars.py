#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# SCRAPER_NAME: PremiumCarsFL
# SCRAPER_VERSION: 1.1.1
# SCRAPER_SITE: premiumcarsfl.com
# SCRAPER_MODE: standalone
# SCRAPER_OUTPUT: json,images

"""
PremiumCarsFL Scraper — single file, no external config.

Target site: https://premiumcarsfl.com
List pages:  https://premiumcarsfl.com/listing-page/page/{page}/

Outputs:
- JSON file in output_dir root: <Dealer>_inventory_<timestamp>.json
- Images per vehicle under: <output_dir>/<Dealer>_<timestamp>/<VIN-or-short-title-hash>/images/img_XX.jpg

Schema (FB/poster-ready):
title, price, year, make, model, trim, vin, mileage, transmission,
exterior_color, interior_color, body_style, fb_body_style, description,
detail_url, images (local paths)

CLI example:
python Premium_cars.py "<OUTPUT_DIR>" --pages 2 --dealer PremiumCarsFL --headless 1 --win-width 1200 --win-height 900
"""

import os
import re
import sys
import json
import time
import shutil
import random
import argparse
import traceback
import hashlib
from datetime import datetime
from urllib.parse import urljoin, urlparse
from typing import List, Optional, Dict

import requests
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException, NoSuchElementException, StaleElementReferenceException, WebDriverException
)

# ----------------- Site constants (no external config) -----------------
LIST_URL_TEMPLATE = "https://premiumcarsfl.com/listing-page/page/{page}/"
BASE_URL = "{uri.scheme}://{uri.netloc}".format(uri=urlparse(LIST_URL_TEMPLATE))

# List page selectors
CARD_CONTAINER_SELECTORS = [".listing-items", ".row"]
CARD_SELECTOR = "article.listing-item"
CARD_TITLE_SELECTORS = [".listing-title a", "h2 a"]
CARD_PRICE_SELECTORS = [".listing-price .price-text", ".price .price-text", ".price-text"]
CARD_LINK_SELECTORS = ["a[href*='/listing/']"]

# Detail page selectors
DETAIL_TITLE_SELECTORS = ["h1.listing-title"]
DETAIL_PRICE_SELECTORS = [".listing-price .price-text", ".price .price-text", ".price-text"]
DETAIL_DESC_SELECTORS = ["#listing-detail-description .description-inner-wrapper", "#listing-detail-description"]

# Detail meta patterns (CSS heuristics + label-based XPath fallback)
META_KEYS = {
    "vin": ["vin"],
    "mileage": ["mileage", "odometer", "miles", "kilometers", "km"],
    "transmission": ["transmission", "gearbox"],
    "exterior_color": ["exterior", "exterior color"],
    "interior_color": ["interior", "interior color", "inside color"],
    "body_style": ["body", "body style", "bodystyle"],
    "trim": ["trim"],
    "year": ["year"],
    "make": ["make", "manufacturer"],
    "model": ["model"]
}

IMAGE_LIST_SELECTORS = [".flexslider .slides", ".gallery", ".thumbnails", ".dws-vehicles-slider-item-container"]
IMAGE_ITEM_SELECTORS = [".flexslider .slides img", ".gallery img", ".thumbnails img", "picture img", "img"]

# ----------------- Helpers -----------------

def log(msg: str):
    # ASCII-only logs to avoid UnicodeEncodeError on some Windows consoles
    safe = (msg or "").encode("ascii", errors="ignore").decode("ascii", errors="ignore")
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {safe}", flush=True)

def gui_event(line: str):
    # Single-line machine-readable events for GUI v4.0
    safe = (line or "").encode("ascii", errors="ignore").decode("ascii", errors="ignore")
    print(f"GUI_EVENT: {safe}", flush=True)

def ensure_dir(p: str):
    os.makedirs(p, exist_ok=True)

def rand_sleep(a=0.2, b=0.6):
    time.sleep(random.uniform(a, b))

def clean_price(text: str) -> str:
    if not text:
        return "N/A"
    digits = "".join(re.findall(r"\d", text))
    return digits if digits else "N/A"

def slugify(s: str, fallback="item"):
    s = re.sub(r"[^a-zA-Z0-9\-_]+", "-", (s or "")).strip("-").lower()
    return s or fallback

def first_nonempty(*vals) -> str:
    for v in vals:
        if v and str(v).strip() and v != "N/A":
            return str(v).strip()
    return "N/A"

def make_driver(headless: bool, w: int, h: int) -> webdriver.Chrome:
    opts = ChromeOptions()
    if headless:
        opts.add_argument("--headless=new")
    opts.add_argument(f"--window-size={w},{h}")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    drv = webdriver.Chrome(options=opts)
    drv.set_page_load_timeout(60)
    return drv

def wait_ready(driver, timeout=45):
    try:
        WebDriverWait(driver, timeout).until(lambda d: d.execute_script("return document.readyState") == "complete")
    except Exception:
        pass

def go(driver, url):
    driver.get(url)
    wait_ready(driver)

def find_first_text(driver, selectors: List[str]) -> str:
    for sel in selectors:
        try:
            el = driver.find_element(By.CSS_SELECTOR, sel)
            t = el.text.strip()
            if t:
                return t
        except Exception:
            continue
    return "N/A"

def find_card_text(card, selectors: List[str]) -> str:
    for sel in selectors:
        try:
            el = card.find_element(By.CSS_SELECTOR, sel)
            t = el.text.strip()
            if t:
                return t
        except Exception:
            continue
    return "N/A"

def find_card_link(card, selectors: List[str]) -> Optional[str]:
    for sel in selectors:
        try:
            el = card.find_element(By.CSS_SELECTOR, sel)
            href = el.get_attribute("href") or ""
            if href:
                return urljoin(BASE_URL, href)
        except Exception:
            continue
    return None

def request_image(url: str, out_path: str, timeout=20) -> bool:
    try:
        r = requests.get(url, stream=True, timeout=timeout)
        if r.status_code == 200:
            with open(out_path, "wb") as f:
                shutil.copyfileobj(r.raw, f)
            return True
    except Exception:
        return False
    return False

BODY_STYLE_MAP = {
    "sedan": "Sedan",
    "coupe": "Coupe",
    "convertible": "Convertible",
    "hatchback": "Hatchback",
    "wagon": "Wagon",
    "suv": "SUV",
    "crossover": "SUV",
    "pickup": "Pickup Truck",
    "truck": "Pickup Truck",
    "van": "Van",
    "minivan": "Minivan",
    "other": "Other",
}

def map_fb_body_style(body_style: str) -> str:
    if not body_style or body_style == "N/A":
        return "Other"
    s = body_style.lower()
    for k, fb in BODY_STYLE_MAP.items():
        if k in s:
            return fb
    return "Other"

def extract_year_make_model(title: str):
    # Basic Y/M/M parser
    year = "N/A"; make = "N/A"; model = "N/A"
    if not title:
        return year, make, model
    parts = title.split()
    if parts and re.match(r"^(19|20)\d{2}$", parts[0]):
        year = parts[0]; parts = parts[1:]
    if parts:
        make = parts[0]
    if len(parts) > 1:
        model = " ".join(parts[1:]).strip()
    return year, make, model

def normalize_trim(trim: str) -> str:
    if not trim or trim == "N/A":
        return "N/A"
    t = re.sub(r"\btrim\b[:\-]?", "", trim, flags=re.IGNORECASE)
    t = re.sub(r"\s+", " ", t).strip()
    return t or "N/A"

def scroll_into_view(driver, el):
    try:
        driver.execute_script("arguments[0].scrollIntoView({behavior:'instant',block:'center'});", el)
    except Exception:
        pass

def safe_find_all(driver, css: str, timeout=0):
    try:
        if timeout > 0:
            WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.CSS_SELECTOR, css)))
        return driver.find_elements(By.CSS_SELECTOR, css)
    except Exception:
        return []

# --- Meta extraction (CSS heuristics + label-based XPath) ---

def text_by_meta_css(driver, key_variants: List[str]) -> str:
    # Look for nodes whose class contains one of the variants, then grab their text/value
    for var in key_variants:
        try:
            els = driver.find_elements(By.CSS_SELECTOR, f".listing-metas [class*='{var}'], [class*='{var}'] .value, li[class*='{var}']")
            for el in els:
                t = el.text.strip()
                if t and not re.match(r"^\s*(vin|mileage|transmission|exterior|interior|body|year|make|model)\s*$", t, re.I):
                    return t
        except Exception:
            continue
    return "N/A"

def text_by_label_xpath(driver, label_variants: List[str]) -> str:
    # Find any element that contains the label text, then take following sibling or parent-sibling text
    for lab in label_variants:
        xpath = f"//*[contains(translate(normalize-space(text()), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), '{lab.lower()}')]"
        try:
            nodes = driver.find_elements(By.XPATH, xpath)
            for n in nodes:
                # following sibling
                try:
                    sib = n.find_element(By.XPATH, "following-sibling::*[1]")
                    t = sib.text.strip()
                    if t:
                        return t
                except Exception:
                    pass
                # parent->value
                try:
                    sib2 = n.find_element(By.XPATH, "../*[position()>1]")
                    t2 = sib2.text.strip()
                    if t2:
                        return t2
                except Exception:
                    pass
        except Exception:
            continue
    return "N/A"

def get_meta_value(driver, key: str) -> str:
    variants = META_KEYS.get(key, [])
    v = text_by_meta_css(driver, variants)
    if v != "N/A":
        return v
    return text_by_label_xpath(driver, variants)

# --- Images ---

def pick_img_src(img_el) -> str:
    try:
        src = (img_el.get_attribute("src") or "").strip()
        if src:
            return src
        srcset = (img_el.get_attribute("srcset") or "").strip()
        if srcset:
            first = srcset.split(",")[0].strip().split(" ")[0]
            return first
        data_src = (img_el.get_attribute("data-src") or "").strip()
        if data_src:
            return data_src
    except Exception:
        pass
    return ""

def get_image_urls(driver, limit=20) -> List[str]:
    urls = []
    try:
        driver.execute_script("window.scrollTo(0, document.body.scrollHeight * 0.4);")
    except Exception:
        pass
    rand_sleep(0.2, 0.5)

    for list_sel in IMAGE_LIST_SELECTORS:
        try:
            containers = driver.find_elements(By.CSS_SELECTOR, list_sel)
            if not containers:
                continue
            items = []
            for item_sel in IMAGE_ITEM_SELECTORS:
                for con in containers:
                    items.extend(con.find_elements(By.CSS_SELECTOR, item_sel))
            for im in items:
                u = pick_img_src(im)
                if u:
                    urls.append(urljoin(BASE_URL, u))
        except Exception:
            continue

    if not urls:
        try:
            imgs = driver.find_elements(By.CSS_SELECTOR, "img")
            for im in imgs:
                u = pick_img_src(im)
                if u:
                    urls.append(urljoin(BASE_URL, u))
        except Exception:
            pass

    seen = set()
    uniq = []
    for u in urls:
        if u not in seen:
            seen.add(u)
            uniq.append(u)
    return uniq[:limit]

# --- Safer per-vehicle folder naming (avoid MAX_PATH) ---

def short_hash(s: str, n: int = 8) -> str:
    try:
        return hashlib.sha1((s or "").encode("utf-8")).hexdigest()[:n]
    except Exception:
        return "00000000"

def build_vehicle_folder_name(title: str, vin: str, detail_url: str) -> str:
    # Prefer VIN if it looks valid
    if vin and re.fullmatch(r"[A-HJ-NPR-Z0-9]{11,17}", vin.strip()):
        return vin.strip()
    # Otherwise use first few title words + 8-char hash
    words = (title or "").split()
    base = "-".join(words[:6])  # cap words
    base = slugify(base)[:50]   # cap length
    h = short_hash(detail_url or title, 8)
    return f"{base}-{h}" if base else h

# --- Core scraping ---

def parse_card(card) -> Dict:
    title = find_card_text(card, CARD_TITLE_SELECTORS)
    price = clean_price(find_card_text(card, CARD_PRICE_SELECTORS))
    detail_url = find_card_link(card, CARD_LINK_SELECTORS)
    return {"title": title or "N/A", "price": price or "N/A", "detail_url": detail_url}

def _bad_make_model(x: str) -> bool:
    if not x or x == "N/A":
        return True
    xl = x.lower()
    bad_tokens = [
        "exterior", "interior", "automatic", "manual", "gasoline", "diesel",
        "price", "balance", "premium cars", "pearl white", "multi-coat"
    ]
    return any(t in xl for t in bad_tokens)

def get_detail(driver) -> Dict:
    title = find_first_text(driver, DETAIL_TITLE_SELECTORS)
    price = clean_price(find_first_text(driver, DETAIL_PRICE_SELECTORS))
    description = find_first_text(driver, DETAIL_DESC_SELECTORS)

    vin = get_meta_value(driver, "vin")
    mileage = get_meta_value(driver, "mileage")
    transmission = get_meta_value(driver, "transmission")
    exterior = get_meta_value(driver, "exterior_color")
    interior = get_meta_value(driver, "interior_color")
    body_style = get_meta_value(driver, "body_style")
    trim = normalize_trim(get_meta_value(driver, "trim"))
    year = get_meta_value(driver, "year")
    make = get_meta_value(driver, "make")
    model = get_meta_value(driver, "model")

    # Fallback from title if needed
    y2, mk2, md2 = extract_year_make_model(title)
    if year in (None, "", "N/A"):
        year = y2
    if _bad_make_model(make):
        make = mk2
    if _bad_make_model(model):
        model = md2

    # Body style -> FB mapping + title fallback
    fb_body = map_fb_body_style(body_style)
    if (not body_style or body_style == "N/A") and title:
        tl = title.lower()
        for k in ["sedan","coupe","convertible","hatchback","wagon","suv","crossover","pickup","truck","van","minivan"]:
            if k in tl:
                body_style = k.capitalize()
                fb_body = map_fb_body_style(body_style)
                break

    return {
        "title": first_nonempty(title),
        "price": first_nonempty(price),
        "year": first_nonempty(year),
        "make": first_nonempty(make),
        "model": first_nonempty(model),
        "trim": first_nonempty(trim),
        "vin": first_nonempty(vin),
        "mileage": first_nonempty(mileage),
        "transmission": first_nonempty(transmission),
        "exterior_color": first_nonempty(exterior),
        "interior_color": first_nonempty(interior),
        "body_style": first_nonempty(body_style),
        "fb_body_style": first_nonempty(fb_body),
        "description": first_nonempty(description),
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("output_dir", help="Output directory (GUI passes as sys.argv[2])")
    ap.add_argument("--dealer", default="PremiumCarsFL")
    ap.add_argument("--pages", type=int, default=1)
    ap.add_argument("--headless", type=int, default=1)
    ap.add_argument("--win-width", type=int, default=1200)
    ap.add_argument("--win-height", type=int, default=900)
    args = ap.parse_args()

    out_base = os.path.abspath(args.output_dir)
    ensure_dir(out_base)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    session_dir = os.path.join(out_base, f"{args.dealer}_{ts}")
    ensure_dir(session_dir)

    gui_event(f"START dealer={args.dealer} pages={args.pages}")
    gui_event(f"OUTPUT_DIR {out_base}")

    driver = make_driver(args.headless == 1, args.win_width, args.win_height)

    all_records = []
    cars = 0
    pics = 0

    try:
        for page in range(1, args.pages + 1):
            page_url = LIST_URL_TEMPLATE.replace("{page}", str(page))
            log(f"[i] List page {page}: {page_url}")
            try:
                go(driver, page_url)
                rand_sleep(0.3, 0.7)
            except WebDriverException:
                log("[x] Failed to open list page")
                gui_event(f"ERROR could-not-open-list-page page={page}")
                continue

            # Find a container (optional) then cards
            for cont in CARD_CONTAINER_SELECTORS:
                try:
                    driver.find_element(By.CSS_SELECTOR, cont)
                    break
                except Exception:
                    continue

            cards = safe_find_all(driver, CARD_SELECTOR)
            if not cards:
                log("[!] No cards found on this page.")
                gui_event(f"ERROR no-cards-found page={page}")
                continue

            for card in cards:
                # minimal info from card
                tries = 0
                while True:
                    try:
                        scroll_into_view(driver, card)
                        minimal = parse_card(card)
                        break
                    except StaleElementReferenceException:
                        tries += 1
                        if tries >= 3:
                            log("[!] Skipping card (stale 3x)")
                            minimal = None
                            break
                        rand_sleep(0.2, 0.4)
                if not minimal:
                    continue

                durl = minimal.get("detail_url")
                if not durl:
                    log("[!] No detail link, skipping vehicle.")
                    gui_event("ERROR missing-detail-url")
                    continue

                # open detail in new tab
                try:
                    driver.execute_script("window.open(arguments[0], '_blank');", durl)
                    driver.switch_to.window(driver.window_handles[-1])
                except Exception:
                    go(driver, durl)

                rand_sleep(0.4, 0.9)

                # detail specs
                try:
                    specs = get_detail(driver)
                except Exception:
                    log("[x] Error reading detail page; skipping.")
                    gui_event("ERROR detail-read-failed")
                    specs = {}

                # merge
                record = {
                    "title": first_nonempty(specs.get("title"), minimal.get("title")),
                    "price": first_nonempty(specs.get("price"), minimal.get("price")),
                    "year": specs.get("year", "N/A"),
                    "make": specs.get("make", "N/A"),
                    "model": specs.get("model", "N/A"),
                    "trim": specs.get("trim", "N/A"),
                    "vin": specs.get("vin", "N/A"),
                    "mileage": specs.get("mileage", "N/A"),
                    "transmission": specs.get("transmission", "N/A"),
                    "exterior_color": specs.get("exterior_color", "N/A"),
                    "interior_color": specs.get("interior_color", "N/A"),
                    "body_style": specs.get("body_style", "N/A"),
                    "fb_body_style": specs.get("fb_body_style", "Other"),
                    "description": specs.get("description", "N/A"),
                    "detail_url": durl,
                    "images": [],
                }

                # images
                images = []
                try:
                    images = get_image_urls(driver, limit=20)
                except Exception:
                    images = []

                # safe, short folder
                vin_slug = build_vehicle_folder_name(record.get("title"), record.get("vin"), durl)
                img_dir = os.path.join(session_dir, vin_slug, "images")
                ensure_dir(img_dir)

                downloaded = 0
                for i, u in enumerate(images, 1):
                    outp = os.path.join(img_dir, f"img_{i:02d}.jpg")
                    if request_image(u, outp):
                        record["images"].append(outp)
                        pics += 1
                        downloaded += 1
                    if downloaded >= 20:
                        break

                all_records.append(record)
                cars += 1

                log(f"[+] {record.get('year')} {record.get('make')} {record.get('model')} | pics {downloaded}")
                gui_event(f"VEHICLE year={record.get('year')} make={record.get('make')} model={record.get('model')} pics={downloaded}")

                # close tab and return
                try:
                    if len(driver.window_handles) > 1:
                        driver.close()
                        driver.switch_to.window(driver.window_handles[0])
                    else:
                        driver.back()
                except Exception:
                    pass
                rand_sleep(0.25, 0.55)

    except KeyboardInterrupt:
        log("[!] Interrupted.")
        gui_event("ERROR interrupted")
    except Exception:
        log("[x] Fatal error:")
        traceback.print_exc()
        gui_event("ERROR fatal")
    finally:
        try:
            driver.quit()
        except Exception:
            pass

    json_name = f"{args.dealer}_inventory_{ts}.json"
    json_path = os.path.join(out_base, json_name)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(all_records, f, indent=2, ensure_ascii=False)

    log(f"[OK] Done. Vehicles: {cars}, Photos: {pics}")
    log(f"[->] JSON saved: {json_path}")
    log(f"[->] Session: {session_dir}")
    gui_event(f"JSON_PATH {json_path}")
    gui_event(f"SESSION_DIR {session_dir}")
    gui_event(f"DONE cars={cars} photos={pics}")

if __name__ == "__main__":
    main()
