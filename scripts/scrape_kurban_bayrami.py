#!/usr/bin/env python3
"""
Kurban Bayramı Namaz Vakitleri Scraper
======================================
Kaynak: https://namazvakitleri.diyanet.gov.tr/tr-TR/{ilce_id}
Diyanet Kurban Bayramı'na birkaç gün kala sayfadaki
`<div class="bayram-vakit-wrapper" data-bayram="kurban">` alanını aktif eder.

Güvenlik Özellikleri:
- İlçe listesini bayram_namazi.json'dan değil, sabit 869 ilçelik locations_data.py'den alır.
  (bayram_namazi.json hiç olmasa bile sıfırdan oluşturup çalışabilir.)
- 869 ilçeye istek atmadan önce Ankara (9206) ve Arnavutköy (9535) üzerinde ön kontrol yapar.
  Diyanet henüz vakitleri yayınlamadıysa (data-bayram="none"), hata vermeden temiz şekilde çıkar.
- Verileri atomik (.tmp -> .json) olarak kaydeder ve mevcut Ramazan Bayramı alanlarını korur.
"""

import argparse
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from locations_data import get_all_districts  # noqa: E402

NAMAZVAKITLERI_URL_TEMPLATE = "https://namazvakitleri.diyanet.gov.tr/tr-TR/{district_id}"
TR_TZ = timezone(timedelta(hours=3))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://namazvakitleri.diyanet.gov.tr/",
}

TIME_RE = re.compile(r"^\d{2}:\d{2}$")


def normalize_time(raw_time: str) -> str:
    t = raw_time.strip()
    if t.count(":") == 2:
        t = t[:5]
    if len(t) == 4 and t[1] == ":":
        t = "0" + t
    return t


def normalize_date_str(raw_date: str) -> str:
    text = html.unescape(raw_date).strip()
    text = re.sub(r"\s*\([^)]*\)\s*", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_year_from_date(date_str: str):
    if not date_str:
        return None
    m = re.search(r"\b(20\d{2})\b", date_str)
    return int(m.group(1)) if m else None


def extract_kurban_from_html(page_html: str):
    """namazvakitleri.diyanet.gov.tr HTML'inden data-bayram='kurban' bilgisini ayıklar."""
    if not page_html:
        return None

    # Ana desen: data-bayram="kurban" içerisindeki iki bayram-info-value-top alanı (1: Tarih, 2: Saat)
    m = re.search(
        r'data-bayram="kurban"[\s\S]{0,1500}?bayram-info-value-top">\s*([^<]+)\s*</span>'
        r'[\s\S]{0,800}?bayram-info-value-top">\s*([\d:]+)',
        page_html,
        re.IGNORECASE,
    )
    if m:
        tarih = normalize_date_str(m.group(1))
        vakit = normalize_time(m.group(2))
        if TIME_RE.match(vakit) and extract_year_from_date(tarih):
            return {"kurban": vakit, "kurban_tarih": tarih}

    # Esnek yedek desen: data-bayram="kurban" bloğu içinde Türkçe tarih ve HH:MM yakalama
    wrapper_match = re.search(
        r'data-bayram="kurban"([\s\S]{0,2000})</div>\s*</div>',
        page_html,
        re.IGNORECASE,
    )
    if wrapper_match:
        block = html.unescape(wrapper_match.group(1))
        date_m = re.search(
            r"(\d{1,2}\s+(?:Ocak|Şubat|Mart|Nisan|Mayıs|Haziran|Temmuz|Ağustos|Eylül|Ekim|Kasım|Aralık)\s+20\d{2}\s+\w+)",
            block,
        )
        time_m = re.search(r"\b(\d{1,2}:\d{2})(?::\d{2})?\b", block)
        if date_m and time_m:
            tarih = normalize_date_str(date_m.group(1))
            vakit = normalize_time(time_m.group(1))
            if TIME_RE.match(vakit):
                return {"kurban": vakit, "kurban_tarih": tarih}

    return None


def fetch_district_kurban(session: requests.Session, district_id: str, retries: int = 2):
    url = NAMAZVAKITLERI_URL_TEMPLATE.format(district_id=district_id)
    last_err = None
    for attempt in range(retries + 1):
        try:
            resp = session.get(url, headers=HEADERS, timeout=20)
            if resp.status_code == 200:
                if 'data-bayram="none"' in resp.text:
                    return None, "data-bayram='none' (Henüz yayınlanmadı)"
                info = extract_kurban_from_html(resp.text)
                return info, (None if info else "HTML içinde kurban bloğu bulunamadı")
            last_err = f"HTTP {resp.status_code}"
        except Exception as exc:
            last_err = str(exc)

        if attempt < retries:
            time.sleep(1.0 * (attempt + 1))

    return None, last_err


def save_atomic(filepath: str, data: dict):
    tmp_path = filepath + ".tmp"
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)
    os.replace(tmp_path, filepath)


def scrape_all(expected_year: int = None, limit: int = 0, dry_run: bool = False, delay: float = 0.2):
    if expected_year is None:
        expected_year = datetime.now(TR_TZ).year

    bayram_file = os.path.join(REPO_ROOT, "bayram_namazi.json")
    all_districts = get_all_districts()
    if limit > 0:
        all_districts = all_districts[:limit]

    session = requests.Session()
    print(f"🔎 Ön kontrol (pre-flight): Diyanet Kurban Bayramı vakitleri kontrol ediliyor (Hedef yıl: {expected_year})...")
    p1, err1 = fetch_district_kurban(session, "9206", retries=1)
    p2, err2 = fetch_district_kurban(session, "9535", retries=1)

    if not p1 or not p2:
        print(
            f"ℹ️ Diyanet henüz {expected_year} Kurban Bayramı namaz vakitlerini yayınlamamış "
            f"(9206: {err1}, 9535: {err2}). Yarın tekrar kontrol edilecek."
        )
        return False

    y1 = extract_year_from_date(p1["kurban_tarih"])
    y2 = extract_year_from_date(p2["kurban_tarih"])
    if y1 != expected_year or y2 != expected_year:
        print(f"ℹ️ Sayfadaki Kurban Bayramı yılı ({y1}/{y2}) hedef yılla ({expected_year}) eşleşmiyor. İşlem atlandı.")
        return False

    print(
        f"   ✅ Kurban Bayramı yayında! "
        f"Ankara (9206): {p1['kurban']} ({p1['kurban_tarih']}) | "
        f"Arnavutköy (9535): {p2['kurban']} ({p2['kurban_tarih']})"
    )

    bayram_data = {}
    if os.path.exists(bayram_file):
        try:
            with open(bayram_file, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    bayram_data = loaded
        except Exception as exc:
            print(f"⚠️ Mevcut bayram_namazi.json okunamadı, yeni kayıt oluşturulacak: {exc}")

    success = 0
    errors = 0
    consecutive_errors = 0
    total = len(all_districts)

    for idx, (province, dist_name, dist_id) in enumerate(all_districts, start=1):
        info, err = fetch_district_kurban(session, dist_id, retries=2)
        if info and extract_year_from_date(info["kurban_tarih"]) == expected_year:
            if dist_id not in bayram_data or not isinstance(bayram_data[dist_id], dict):
                bayram_data[dist_id] = {}
            bayram_data[dist_id]["kurban"] = info["kurban"]
            bayram_data[dist_id]["kurban_tarih"] = info["kurban_tarih"]

            success += 1
            consecutive_errors = 0
            if idx <= 5 or idx % 50 == 0 or idx == total:
                print(f"   [{idx}/{total}] ✅ {province} / {dist_name} ({dist_id}): {info['kurban']} ({info['kurban_tarih']})")
        else:
            errors += 1
            consecutive_errors += 1
            print(f"   [{idx}/{total}] ❌ {province} / {dist_name} ({dist_id}): {err}")

        if not dry_run and idx % 100 == 0 and success > 0:
            save_atomic(bayram_file, bayram_data)
            print(f"   --- Ara kayıt tamamlandı ({idx}/{total}) ---")

        if consecutive_errors >= 15:
            print("❌ Üst üste 15 hata alındı! Muhtemel erişim engeli, işlem durduruluyor.")
            if not dry_run and success > 0:
                save_atomic(bayram_file, bayram_data)
            return False

        if idx < total and delay > 0:
            time.sleep(delay)

    print(f"\n{'=' * 55}")
    print(f"📊 Çekim Özeti: Başarılı={success}/{total}, Hata={errors}")

    if dry_run:
        print("🧪 DRY-RUN (Test Modu): bayram_namazi.json dosyasına yazılmadı.")
        print(f"{'=' * 55}")
        return success > 0

    if success > 0:
        save_atomic(bayram_file, bayram_data)
        print(f"💾 Kaydedildi (Atomik): {bayram_file}")
        print(f"{'=' * 55}")
        return True

    return False


def main():
    parser = argparse.ArgumentParser(description="Diyanet Kurban Bayramı Namaz Vakitleri Scraper")
    parser.add_argument("--expected-year", type=int, default=None, help="Beklenen bayram yılı (örn: 2027)")
    parser.add_argument("--limit", type=int, default=0, help="Sadece ilk N ilçeyi çek (test için)")
    parser.add_argument("--dry-run", action="store_true", help="Dosyaya yazmadan canlı çekim testi yap")
    parser.add_argument("--delay", type=float, default=0.2, help="İstekler arası bekleme süresi (saniye)")
    args = parser.parse_args()

    scrape_all(
        expected_year=args.expected_year,
        limit=args.limit,
        dry_run=args.dry_run,
        delay=args.delay,
    )


if __name__ == "__main__":
    main()
