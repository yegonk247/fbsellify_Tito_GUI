import sys
# ─── Force UTF‑8 console output on Windows ──────────────────────────────────────
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="ignore")
    sys.stderr.reconfigure(encoding="utf-8", errors="ignore")

import os
import time
import json
import requests
import traceback
from datetime import datetime
import argparse
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import NoSuchElementException

# === Argument parsing ===
parser = argparse.ArgumentParser(description="Universal Vehicle Scraper")
parser.add_argument('--headless', action='store_true',
                    help='Run Chrome in headless mode')
parser.add_argument('--dealer', '-d', type=str,
                    help='Dealer name prefix for output folders (default: script name)')
parser.add_argument('pages', type=int, nargs='?', default=4,
                    help='Number of inventory pages to scrape (default: 4)')
parser.add_argument('output_dir', nargs='?', 
                    default=os.path.dirname(os.path.abspath(__file__)),
                    help='Base directory to save JSON & images into')
# ← **Here are the two new flags** that fix the “unrecognized arguments” error:
parser.add_argument('--win-width',  type=int, default=400,
                    help='Browser window width (pixels)')
parser.add_argument('--win-height', type=int, default=300,
                    help='Browser window height (pixels)')
# Optional: forward any extra Chrome flags from the GUI
parser.add_argument('--chrome-args', nargs='*', default=[],
                    help='Additional flags to forward to Chrome')
args = parser.parse_args()

# === Resolve & create directories ===
base_dir    = Path(args.output_dir).expanduser().resolve()
script_name = Path(__file__).stem
dealer      = args.dealer if args.dealer else script_name

ROOT_DIR = base_dir / dealer
ROOT_DIR.mkdir(parents=True, exist_ok=True)
print(f"Using root folder: {ROOT_DIR}")

OUTPUT_FILE = ROOT_DIR / f"{dealer}_inventory.json"
IMAGE_ROOT  = ROOT_DIR / "vehicle_images"
IMAGE_ROOT.mkdir(parents=True, exist_ok=True)

# === Start Chrome with GUI‑driven size ===
options = Options()
options.add_argument(f"--window-size={args.win_width},{args.win_height}")
options.add_argument("--window-position=0,0")
# forward any extra Chrome flags your GUI sent
for opt in args.chrome_args:
    options.add_argument(opt)
if args.headless:
    options.add_argument("--headless")

driver = webdriver.Chrome(options=options)
# enforce size/position again in case flags get ignored
driver.set_window_size(args.win_width, args.win_height)
driver.set_window_position(0, 0)

def extract_field(label):
    try:
        xpath = f"//span[text()='{label}']/following-sibling::span"
        return driver.find_element(By.XPATH, xpath).text.strip()
    except:
        return "N/A"

try:
    all_vehicles = []
    seen_links   = set()

    for page in range(1, args.pages + 1):
        print(f"Loading page {page}...")
        driver.get(f"https://www.carbuysell.net/inventory/?page_no={page}")
        time.sleep(3)

        cards = driver.find_elements(By.CLASS_NAME, "dws-vdp-image-wrapper")
        if not cards:
            print(f"No cards found on page {page}, stopping.")
            break

        for card in cards:
            try:
                title_el = card.find_element(By.CLASS_NAME, "imcc-container")
                title    = title_el.get_attribute("data-title")
                link     = card.find_element(By.TAG_NAME, "a").get_attribute("href")
                if not link or link in seen_links:
                    continue
                seen_links.add(link)

                driver.execute_script("window.open(arguments[0]);", link)
                driver.switch_to.window(driver.window_handles[1])
                WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located(
                        (By.CSS_SELECTOR, "h1.dws-section-heading-title")
                    )
                )

                try:
                    vtitle = driver.find_element(
                        By.CSS_SELECTOR, "h1.dws-section-heading-title"
                    ).text.strip()
                except NoSuchElementException:
                    vtitle = "No Title"

                try:
                    price = driver.find_element(
                        By.XPATH,
                        "//span[text()='Sale Price:']/following-sibling::span"
                    ).text.strip()
                except NoSuchElementException:
                    try:
                        price = driver.find_element(
                            By.CSS_SELECTOR,
                            "span.field-value.notranslate, span.vehicle-value.notranslate"
                        ).text.strip()
                    except:
                        price = "N/A"

                details_map = {
                    'VIN': 'vin', 'Mileage': 'mileage', 'Engine': 'engine',
                    'Drivetrain': 'drivetrain', 'Transmission': 'transmission',
                    'Trim': 'trim', 'Stock Number': 'stock_number',
                    'Exterior Color': 'exterior_color',
                    'Interior Color': 'interior_color'
                }
                data = {key: extract_field(label)
                        for label, key in details_map.items()}

                safe_name = vtitle.replace(' ', '_').replace('/', '-')[:40]
                img_dir   = IMAGE_ROOT / safe_name
                img_dir.mkdir(exist_ok=True)

                imgs  = driver.find_elements(By.CSS_SELECTOR, "img.vehicle-image")
                saved = []
                seen  = set()
                for img in imgs:
                    url = img.get_attribute("data-base-img-url") or img.get_attribute("src")
                    if not url or url in seen:
                        continue
                    seen.add(url)
                    for old, new in [
                        ('/160/120/', '/1024/768/'),
                        ('/320/240/', '/1024/768/'),
                        ('/640/480/', '/1024/768/'),
                    ]:
                        url = url.replace(old, new)
                    for _ in range(3):
                        try:
                            resp = requests.get(url, timeout=10)
                            resp.raise_for_status()
                            ext   = url.split('.')[-1].split('?')[0]
                            fpath = img_dir / f"img_{len(saved)+1}.{ext}"
                            fpath.write_bytes(resp.content)
                            saved.append(str(fpath))
                            print(f"Downloaded image {len(saved)}")
                            break
                        except:
                            time.sleep(1)
                    if len(saved) >= 20:
                        break

                record = {
                    "title":        vtitle,
                    "price":        price,
                    "link":         link,
                    **data,
                    "images":       saved,
                    "image_folder": str(img_dir),
                    "last_seen":    datetime.now().isoformat()
                }
                all_vehicles.append(record)
                print(f"{vtitle} | {data.get('vin','N/A')} | {price} | {len(saved)} images saved")

                driver.close()
                driver.switch_to.window(driver.window_handles[0])

            except Exception as e:
                print(f"Error on vehicle: {e}")
                traceback.print_exc()
                if len(driver.window_handles) > 1:
                    driver.close()
                    driver.switch_to.window(driver.window_handles[0])

    # Save JSON at the end
    with open(OUTPUT_FILE, 'w', encoding='utf-8') as f:
        json.dump(all_vehicles, f, indent=2, ensure_ascii=False)
    print(f"Scraping complete! {len(all_vehicles)} vehicles saved to {OUTPUT_FILE}")

finally:
    driver.quit()
