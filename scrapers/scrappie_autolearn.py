"""
Auto-learn scraper configuration script: scrappie_autolearn.py
Place this file in the same directory as your GUI script (e.g. GUI2.py).

Usage from GUI:
    python scrappie_autolearn.py "https://example.com/inventory?page={page}" 4 --output detected_config.json

Dependencies:
    pip install requests beautifulsoup4 lxml scrapy

What it does:
 1. Fetches page 1 of the provided URL template.
 2. Heuristically detects the repeating listing container and selectors for title, price, link, and images.
 3. Builds a temporary JSON config file.
 4. Invokes generic_scraper.py with that temp config.
 5. Moves the scraper output to your specified --output file.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

import requests
from bs4 import BeautifulSoup


def autodetect_list_config(template_url: str, num_pages: int) -> dict:
    first_url = template_url.format(page=1)
    print(f"[AutoDetect] Fetching {first_url}")
    resp = requests.get(first_url)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, 'lxml')

    # find container with many repeated child tags
    candidates = []
    for tag in soup.find_all():
        names = [c.name for c in tag.find_all(recursive=False)]
        counts = {n: names.count(n) for n in set(names)}
        max_count = max(counts.values()) if counts else 0
        if max_count >= 3:
            candidates.append((max_count, tag))
    if not candidates:
        raise RuntimeError("No repeating container detected.")
    container = max(candidates, key=lambda x: x[0])[1]
    item_selector = container.name
    print(f"[AutoDetect] Using container '{item_selector}' as item selector")

    sample = soup.select(item_selector)[0]
    text = sample.get_text(separator=' ')

    # title: first header tag or longest short text
    hdr = sample.find(['h1','h2','h3'])
    title_selector = f"{item_selector} {hdr.name}" if hdr else item_selector

    # price: first $123 pattern
    price_match = re.search(r"\$[\d,]+", text)
    price_text = price_match.group(0) if price_match else ''

    # detail link: <a> with deeper URL path
    links = [a['href'] for a in sample.find_all('a', href=True)]
    detail_link = None
    for link in links:
        if link.startswith('http') and link.count('/') > first_url.count('/'):
            detail_link = link
            break
    detail_selector = f"{item_selector} a[href]"

    # image thumbnail
    img_selector = f"{item_selector} img"

    return {
        "name": os.path.basename(template_url),
        "start_url_template": template_url,
        "pagination": {"start": 1, "end": num_pages},
        "listing": {
            "item_selector": item_selector,
            "fields": {
                "title":       {"selector": title_selector,    "type": "text"},
                "price":       {"selector": item_selector,       "type": "text", "regex": price_text},
                "detail_link": {"selector": detail_selector,     "type": "attr", "attr": "href"},
                "thumb":       {"selector": img_selector,        "type": "attr", "attr": "src"}
            }
        },
        "detail": {
            "fields": {},
            "images_selector": img_selector,
            "images_limit": 20
        }
    }


def main():
    parser = argparse.ArgumentParser(description="Auto-learn scraper config and run generic_scraper")
    parser.add_argument('template_url', help='URL template containing {page}')
    parser.add_argument('pages', type=int, help='Number of pages to scrape')
    parser.add_argument('--output', default='detected_config.json', help='Filename for final config')
    args = parser.parse_args()

    cfg = autodetect_list_config(args.template_url, args.pages)

    # write temp config
    with tempfile.NamedTemporaryFile(suffix='.json', delete=False, mode='w', encoding='utf-8') as tf:
        json.dump(cfg, tf, indent=2)
        temp_path = tf.name
    print(f"[AutoDetect] Temporary config at {temp_path}")

    # run generic_scraper
    gs_path = os.path.join(os.path.dirname(__file__), 'generic_scraper.py')
    subprocess.run([sys.executable, gs_path, temp_path], check=True)

    # move output.json to --output
    src = os.path.join(os.getcwd(), 'output.json')
    dst = os.path.join(os.getcwd(), args.output)
    os.replace(src, dst)
    print(f"[AutoDetect] Final config and data saved to {dst}")

    # cleanup
    os.remove(temp_path)

if __name__ == '__main__':
    main()
