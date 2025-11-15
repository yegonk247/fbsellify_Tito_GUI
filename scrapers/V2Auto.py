#!/usr/bin/env python3
# V2Auto Scraper (DealerCenter) — GUI v4 ready
# Features:
# - Smart pagination (supports ?page_no= and /page/)
# - Single-tab navigation
# - Configurable image cap (--max-images)
# - Folder names = year_make_model_stockOrVIN
# - JSON name forced to V2Auto_inventory.json
# - Cleaner logging, auto-stop on duplicate page

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="ignore")
    sys.stderr.reconfigure(encoding="utf-8", errors="ignore")

import os, io, re, json, time, traceback, requests
from pathlib import Path
from datetime import datetime
from urllib.parse import urlparse, urljoin
import argparse

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException

# ---------- Args ----------
p = argparse.ArgumentParser()
p.add_argument("output_dir")
p.add_argument("--pages", type=int, default=3)
p.add_argument("--max-images", type=int, default=20)
p.add_argument("--headless", action="store_true")
p.add_argument("--win-width", type=int, default=1200)
p.add_argument("--win-height", type=int, default=800)
p.add_argument("--chrome-args", nargs="*", default=[])
p.add_argument("--dealer", type=str, default="V2Auto")
args = p.parse_args()

BASE = "https://www.v2auto.com"
ROOT = Path(args.output_dir).expanduser().resolve()
ROOT.mkdir(parents=True, exist_ok=True)
OUT_JSON = ROOT / "V2Auto_inventory.json"
IMG_ROOT = ROOT / "vehicle_images"
IMG_ROOT.mkdir(parents=True, exist_ok=True)

print(f"[OK] Using root folder: {ROOT}")
print(f"[i] Will write JSON to: {OUT_JSON}")

# ---------- Browser ----------
opts = Options()
opts.add_argument(f"--window-size={args.win_width},{args.win_height}")
opts.add_argument("--window-position=0,0")
opts.add_argument("--disable-gpu")
opts.add_argument("--no-sandbox")
if args.headless:
    opts.add_argument("--headless=new")
for a in args.chrome_args:
    opts.add_argument(a)

driver = webdriver.Chrome(options=opts)
wait = WebDriverWait(driver, 15)

# ---------- Helpers ----------
def normalize_url(u):
    if not u:
        return ""
    if u.startswith("//"): return "https:" + u
    if u.startswith("/"): return urljoin(BASE, u)
    return u

def safe_slug(s, maxlen=64):
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", s or "vehicle")
    return s[:maxlen]

def parse_ymm(title):
    m = re.match(r"^(\d{4})\s+(.+)$", title or "")
    if m: return m.group(1), m.group(2).strip()
    return "", title.strip()

def wait_for_ready():
    for _ in range(50):
        try:
            if driver.execute_script("return document.readyState") == "complete":
                return
        except: pass
        time.sleep(0.25)

def get_title():
    sels = [
        "h1.fa.title",
        "meta[property='og:title']",
        "h1.dws-section-heading-title",
        "h1.vehicle-title",
        "h1.page-title"
    ]
    for sel in sels:
        try:
            el = driver.find_element(By.CSS_SELECTOR, sel)
            return el.get_attribute("content") if el.tag_name == "meta" else el.text.strip()
        except: continue
    return ""

def get_price():
    sels = [
        "span.dws-single-field-value.dws-vdp-single-field-value-vehicleprice",
        "span.dws-vehicle-price-value",
        "div.vehicle-price span.amount"
    ]
    for sel in sels:
        try:
            txt = driver.find_element(By.CSS_SELECTOR, sel).text.strip()
            if txt: return txt
        except: continue
    return ""

def get_fields():
    mapping = {
        "VIN": "vin",
        "Mileage": "mileage",
        "Engine": "engine",
        "Drivetrain": "drivetrain",
        "Transmission": "transmission",
        "Trim": "trim",
        "Stock No.": "stock_number",
        "Exterior Color": "exterior_color",
        "Interior Color": "interior_color"
    }
    data = {}
    try:
        labels = driver.find_elements(By.CSS_SELECTOR, ".dws-vehicle-fields-label")
        values = driver.find_elements(By.CSS_SELECTOR, ".dws-vehicle-fields-value")
        for i in range(min(len(labels), len(values))):
            l = labels[i].text.strip().rstrip(":")
            v = values[i].text.strip()
            key = mapping.get(l)
            if key: data[key] = v
    except: pass
    return data

def get_description():
    sels = [
        "div#DWS_VDP_Seller_Notes_6",
        "div[id^='DWS_VDP_Seller_Notes_']",
        "div.vehicle-description"
    ]
    for sel in sels:
        try:
            txt = driver.find_element(By.CSS_SELECTOR, sel).text.strip()
            if txt: return txt
        except: continue
    return ""

def collect_images(folder):
    folder.mkdir(parents=True, exist_ok=True)
    imgs, seen = [], set()
    sels = [
        "div.dws-vdp-media-slider-container img",
        "img[data-src]",
        "img.dws-img-with-popup"
    ]
    for sel in sels:
        for el in driver.find_elements(By.CSS_SELECTOR, sel):
            src = el.get_attribute("data-src") or el.get_attribute("src")
            src = normalize_url(src)
            if not src or src in seen: continue
            seen.add(src)
            try:
                r = requests.get(src, timeout=10)
                if not r.ok: continue
                ext = src.split(".")[-1].split("?")[0]
                if len(ext) > 5 or not ext: ext = "jpg"
                out = folder / f"img_{len(imgs)+1}.{ext}"
                out.write_bytes(r.content)
                imgs.append(str(out))
                if len(imgs) >= args.max_images:
                    return imgs
            except: pass
    return imgs

# ---------- Pagination ----------
def get_card_links_on_page(page_num):
    cards, seen, links = [], set(), []
    sels = [
        ".dws-listing-image-wrapper a[href*='/inventory/']",
        ".dws-listing-button-wrapper a[href*='/inventory/']"
    ]
    containers = [
        "div.dws-listing-vehicle-wrapper",
        "div.dws-listing-item"
    ]
    for sel in containers:
        c = driver.find_elements(By.CSS_SELECTOR, sel)
        if c: cards = c; break
    print(f"[i] Found {len(cards)} cards on page {page_num}")
    for card in cards:
        for s in sels:
            try:
                a = card.find_element(By.CSS_SELECTOR, s)
                href = a.get_attribute("href")
                if href and "/inventory/" in href and href not in seen:
                    seen.add(href)
                    links.append(href)
                    break
            except: continue
    return links

def load_listing_page(page_num, prev_first):
    if page_num == 1:
        driver.get(f"{BASE}/inventory/")
    else:
        driver.get(f"{BASE}/inventory/?page_no={page_num}")
    time.sleep(1.8)
    links = get_card_links_on_page(page_num)
    if links and (prev_first is None or links[0] != prev_first):
        return links
    # fallback: /page/
    if page_num > 1:
        driver.get(f"{BASE}/inventory/page/{page_num}/")
        time.sleep(1.5)
        links = get_card_links_on_page(page_num)
    return links

# ---------- Main ----------
cars, seen, prev_first = [], set(), None

try:
    for pg in range(1, args.pages + 1):
        print(f"[i] Processing page {pg}")
        links = load_listing_page(pg, prev_first)
        if not links:
            print(f"[!] No links on page {pg}, stopping.")
            break
        prev_first = links[0]
        for link in links:
            if link in seen: continue
            seen.add(link)
            driver.get(link)
            wait_for_ready()
            title = get_title()
            price = get_price()
            fields = get_fields()
            desc = get_description()
            year, make_model = parse_ymm(title)
            slug_parts = [year, make_model, fields.get("stock_number") or fields.get("vin")]
            folder = IMG_ROOT / safe_slug("_".join([x for x in slug_parts if x]))
            imgs = collect_images(folder)
            car = {
                "title": title, "price": price, "link": link,
                "vin": fields.get("vin",""), "mileage": fields.get("mileage",""),
                "engine": fields.get("engine",""), "transmission": fields.get("transmission",""),
                "drivetrain": fields.get("drivetrain",""),
                "exterior_color": fields.get("exterior_color",""),
                "interior_color": fields.get("interior_color",""),
                "stock_number": fields.get("stock_number",""),
                "description": desc, "images": imgs,
                "image_folder": str(folder), "year": year, "make_model": make_model,
                "last_seen": datetime.now().isoformat()
            }
            cars.append(car)
            print(f"[+] Saved: {title or link} | {len(imgs)} img")
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(cars, f, indent=2, ensure_ascii=False)
    print(f"[OK] Scraping complete — {len(cars)} vehicles saved → {OUT_JSON}")
finally:
    driver.quit()
