#!/usr/bin/env python3
"""
Ramazan Bayramı Namaz Vakitleri Scraper (Yeni Diyanet Kurul + Yedek Kaynaklı)
=============================================================================
1. Ana Kaynak: https://kurul.diyanet.gov.tr/tr/imsakiye/x/{ilce_id}
   (Din İşleri Yüksek Kurulu'nun yenilenen SSR imsakiye sayfası — GET isteği)
2. Yedek Kaynak: https://namazvakitleri.diyanet.gov.tr/tr-TR/{ilce_id}
   (Bayrama birkaç gün kala açılan data-bayram="ramazan" kutusu)

Güvenlik Özellikleri:
- Veri çekilmeden önce asla mevcut bayram_namazi.json dosyasını silmez / taşımaz.
- Önce örnek ilçeler (Ankara 9206, Arnavutköy 9535) üzerinde ön kontrol (pre-flight) yapar
  ve çekilen tarihin hedef yıla ait olduğunu doğrular.
- Başarılı çekim sonrası eski yılın dosyasını kopyalayarak arşivler ve atomik (.tmp -> .json) yazar.
"""

import argparse
import html
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

# Kendi dizinimizdeki 869 ilçelik sabit listeyi yükle
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from locations_data import get_all_districts  # noqa: E402

KURUL_URL_TEMPLATE = "https://kurul.diyanet.gov.tr/tr/imsakiye/x/{district_id}"
NAMAZVAKITLERI_URL_TEMPLATE = "https://namazvakitleri.diyanet.gov.tr/tr-TR/{district_id}"

TR_TZ = timezone(timedelta(hours=3))

HEADERS_KURUL = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://kurul.diyanet.gov.tr/tr/imsakiye",
}

HEADERS_NAMAZ = {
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
    """'9 Mart 2027 Salı (1 Şevval 1448)' -> '9 Mart 2027 Salı'"""
    text = html.unescape(raw_date).strip()
    # Parantez içi Hicri tarihi temizle
    text = re.sub(r"\s*\([^)]*\)\s*", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_year_from_date(date_str: str):
    if not date_str:
        return None
    m = re.search(r"\b(20\d{2})\b", date_str)
    return int(m.group(1)) if m else None


def extract_from_kurul_html(page_html: str):
    """Yeni kurul.diyanet.gov.tr/tr/imsakiye sayfasından Ramazan Bayramı namaz vaktini ayıklar."""
    if not page_html:
        return None

    # Desen 1 (Tablo altındaki detaylı satır):
    # <div><div class="font-bold text-base">Ramazan Bayramı namazı</div>
    # <div class="text-xs text-white/75 mt-0.5">9 Mart 2027 Salı (1 Şevval 1448)</div></div>...
    # <span class="tabular-nums text-2xl font-bold">07:59</span>
    m1 = re.search(
        r"Ramazan\s+Bayram[ıi]\s+namaz[ıi]\s*</div>\s*<div[^>]*>([^<]+)</div>"
        r"[\s\S]{0,400}?<span[^>]*tabular-nums[^>]*>\s*(\d{1,2}:\d{2})\s*</span>",
        page_html,
        re.IGNORECASE,
    )
    if m1:
        tarih = normalize_date_str(m1.group(1))
        vakit = normalize_time(m1.group(2))
        if TIME_RE.match(vakit) and extract_year_from_date(tarih):
            return {"ramazan": vakit, "tarih": tarih}

    # Desen 2 (Üst özet kartı):
    # Bayram Namazı</div> <div class="... tabular-nums">07:59</div><div class="...">9 Mart 2027 Salı</div>
    m2 = re.search(
        r"Bayram\s+Namaz[ıi]\s*</div>\s*<div[^>]*>\s*(\d{1,2}:\d{2})\s*</div>\s*<div[^>]*>([^<]+)</div>",
        page_html,
        re.IGNORECASE,
    )
    if m2:
        vakit = normalize_time(m2.group(1))
        tarih = normalize_date_str(m2.group(2))
        if TIME_RE.match(vakit) and extract_year_from_date(tarih):
            return {"ramazan": vakit, "tarih": tarih}

    # Desen 3 (Eski format geriye dönük uyumluluk):
    m3_time = re.search(r"Bayram\s+Namaz[ıi]\s*:\s*</span>\s*(\d{1,2}:\d{2})", page_html, re.IGNORECASE)
    m3_date = re.search(r"<b>\s*(\d{1,2}\s+\w+\s+20\d{2}\s+\w+)\s*<span>\s*Ramazan\s+Bayram", page_html, re.IGNORECASE)
    if m3_time and m3_date:
        vakit = normalize_time(m3_time.group(1))
        tarih = normalize_date_str(m3_date.group(1))
        if TIME_RE.match(vakit):
            return {"ramazan": vakit, "tarih": tarih}

    return None


def extract_from_namazvakitleri_html(page_html: str):
    """Yedek kaynak: namazvakitleri.diyanet.gov.tr üzerindeki data-bayram='ramazan' bloğu."""
    if not page_html:
        return None

    m = re.search(
        r'data-bayram="ramazan"[\s\S]{0,1200}?bayram-info-value-top">\s*([^<]+)\s*</span>'
        r'[\s\S]{0,600}?bayram-info-value-top">\s*([\d:]+)',
        page_html,
        re.IGNORECASE,
    )
    if m:
        tarih = normalize_date_str(m.group(1))
        vakit = normalize_time(m.group(2))
        if TIME_RE.match(vakit) and extract_year_from_date(tarih):
            return {"ramazan": vakit, "tarih": tarih}

    return None


def fetch_district_ramazan(session: requests.Session, district_id: str, source: str = "kurul", retries: int = 2):
    """Tek bir ilçe için Ramazan Bayramı namaz vaktini çeker."""
    url = (
        KURUL_URL_TEMPLATE.format(district_id=district_id)
        if source == "kurul"
        else NAMAZVAKITLERI_URL_TEMPLATE.format(district_id=district_id)
    )
    headers = HEADERS_KURUL if source == "kurul" else HEADERS_NAMAZ

    last_err = None
    for attempt in range(retries + 1):
        try:
            resp = session.get(url, headers=headers, timeout=20)
            if resp.status_code == 200:
                info = (
                    extract_from_kurul_html(resp.text)
                    if source == "kurul"
                    else extract_from_namazvakitleri_html(resp.text)
                )
                return info, None
            last_err = f"HTTP {resp.status_code}"
        except Exception as exc:
            last_err = str(exc)

        if attempt < retries:
            time.sleep(1.0 * (attempt + 1))

    return None, last_err


def select_active_source(session: requests.Session, expected_year: int):
    """Örnek ilçelerle (Ankara 9206 ve Arnavutköy 9535) hangi kaynağın hedef yılı sunduğunu doğrular."""
    for source_name in ("kurul", "namazvakitleri"):
        print(f"🔎 Ön kontrol (pre-flight): '{source_name}' kaynağı test ediliyor (Hedef yıl: {expected_year})...")
        p1, err1 = fetch_district_ramazan(session, "9206", source=source_name, retries=1)
        p2, err2 = fetch_district_ramazan(session, "9535", source=source_name, retries=1)

        if p1 and p2:
            y1 = extract_year_from_date(p1["tarih"])
            y2 = extract_year_from_date(p2["tarih"])
            # Ankara ve İstanbul vakitleri birbirinden farklı olmalı (aynı şehre fallback olmadığını kanıtlar)
            if y1 == expected_year and y2 == expected_year and p1["ramazan"] != p2["ramazan"]:
                print(
                    f"   ✅ '{source_name}' doğrulandı! "
                    f"Ankara (9206): {p1['ramazan']} ({p1['tarih']}) | "
                    f"Arnavutköy (9535): {p2['ramazan']} ({p2['tarih']})"
                )
                return source_name
            else:
                print(
                    f"   ⚠️ '{source_name}' yanıt döndü ancak yıl veya ilçe ayrımı eşleşmedi: "
                    f"9206={p1}, 9535={p2}"
                )
        else:
            print(f"   ℹ️ '{source_name}' henüz hazır değil (9206: {p1 or err1}, 9535: {p2 or err2})")

    return None


def archive_old_bayram_file_safely(bayram_file: str, new_year: int):
    """Mevcut bayram_namazi.json eski bir yıla aitse kopyalayarak (silmeden!) ilgili yıl klasörüne arşivler."""
    if not os.path.exists(bayram_file):
        return

    try:
        with open(bayram_file, "r", encoding="utf-8") as f:
            old_data = json.load(f)
        if not isinstance(old_data, dict) or not old_data:
            return

        sample = next(iter(old_data.values()))
        old_year = extract_year_from_date(sample.get("tarih", "")) or extract_year_from_date(
            sample.get("kurban_tarih", "")
        )

        if old_year and old_year < new_year:
            archive_dir = os.path.join(os.path.dirname(bayram_file), str(old_year))
            os.makedirs(archive_dir, exist_ok=True)
            archive_path = os.path.join(archive_dir, "bayram_namazi.json")
            shutil.copy2(bayram_file, archive_path)
            print(f"📦 Eski bayram verisi güvenli şekilde arşivlendi: {archive_path}")
    except Exception as exc:
        print(f"⚠️ Eski bayram dosyası arşivlenirken uyarı: {exc}")


def scrape_all(expected_year: int = None, limit: int = 0, dry_run: bool = False, delay: float = 0.2):
    if expected_year is None:
        expected_year = datetime.now(TR_TZ).year

    bayram_file = os.path.join(REPO_ROOT, "bayram_namazi.json")
    all_districts = get_all_districts()
    if limit > 0:
        all_districts = all_districts[:limit]

    session = requests.Session()
    active_source = select_active_source(session, expected_year)
    if not active_source:
        print(
            f"ℹ️ Diyanet kaynaklarında henüz {expected_year} yılı Ramazan Bayramı namaz vakti yayınlanmamış. "
            "Mevcut bayram_namazi.json korundu."
        )
        return False

    # Mevcut dosyayı oku (aynı/gelecek yıl Kurban verisi varsa korumak için)
    existing_data = {}
    if os.path.exists(bayram_file):
        try:
            with open(bayram_file, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    existing_data = loaded
        except Exception as exc:
            print(f"⚠️ Mevcut bayram_namazi.json okunamadı: {exc}")

    scraped = {}
    errors = 0
    consecutive_errors = 0
    total = len(all_districts)

    print(f"\n🌐 {total} ilçe için '{active_source}' kaynağından {expected_year} Ramazan Bayramı vakitleri çekiliyor...")

    for idx, (province, dist_name, dist_id) in enumerate(all_districts, start=1):
        info, err = fetch_district_ramazan(session, dist_id, source=active_source, retries=2)
        if info and extract_year_from_date(info["tarih"]) == expected_year:
            entry = dict(info)
            # Eğer mevcut kayıtta aynı veya gelecek yıla ait Kurban Bayramı verisi varsa koru
            old_entry = existing_data.get(dist_id, {})
            old_kurban_year = extract_year_from_date(old_entry.get("kurban_tarih", ""))
            if old_entry.get("kurban") and old_kurban_year and old_kurban_year >= expected_year:
                entry["kurban"] = old_entry["kurban"]
                entry["kurban_tarih"] = old_entry["kurban_tarih"]

            scraped[dist_id] = entry
            consecutive_errors = 0
            if idx <= 5 or idx % 50 == 0 or idx == total:
                print(f"   [{idx}/{total}] ✅ {province} / {dist_name} ({dist_id}): {info['ramazan']} ({info['tarih']})")
        else:
            errors += 1
            consecutive_errors += 1
            print(f"   [{idx}/{total}] ❌ {province} / {dist_name} ({dist_id}): {err or 'Veri/Yıl eşleşmedi'}")
            if consecutive_errors >= 15:
                print("❌ Üst üste 15 hata alındı! Mevcut dosya bozulmadan işlem durduruluyor.")
                return False

        if idx < total and delay > 0:
            time.sleep(delay)

    print(f"\n{'=' * 55}")
    print(f"📊 Çekim Özeti: Başarılı={len(scraped)}/{total}, Hata={errors}")

    if dry_run:
        print("🧪 DRY-RUN (Test Modu): bayram_namazi.json dosyasına yazılmadı.")
        print(f"{'=' * 55}")
        return len(scraped) > 0

    min_required = total if limit > 0 else 850
    if len(scraped) < min_required:
        print(
            f"❌ Yetersiz ilçe sayısı ({len(scraped)} < {min_required}). "
            "Güvenlik nedeniyle mevcut bayram_namazi.json üzerine yazılmadı!"
        )
        return False

    # Birkaç ilçede anlık ağ hatası olduysa mevcut kayıtlardan kaybetmemek için birleştir
    final_data = {}
    for _, _, dist_id in all_districts:
        if dist_id in scraped:
            final_data[dist_id] = scraped[dist_id]
        elif dist_id in existing_data:
            final_data[dist_id] = existing_data[dist_id]

    # Önce eski dosyayı güvenli şekilde arşivle, sonra atomik yaz
    archive_old_bayram_file_safely(bayram_file, expected_year)

    tmp_file = bayram_file + ".tmp"
    with open(tmp_file, "w", encoding="utf-8", newline="\n") as f:
        json.dump(final_data, f, ensure_ascii=False, indent=4)

    os.replace(tmp_file, bayram_file)
    print(f"💾 Kaydedildi (Atomik): {bayram_file} ({len(final_data)} ilçe)")
    print(f"{'=' * 55}")
    return True


def main():
    parser = argparse.ArgumentParser(description="Diyanet Ramazan Bayramı Namaz Vakitleri Scraper")
    parser.add_argument("--expected-year", type=int, default=None, help="Beklenen bayram yılı (örn: 2027)")
    parser.add_argument("--limit", type=int, default=0, help="Sadece ilk N ilçeyi çek (test için)")
    parser.add_argument("--dry-run", action="store_true", help="Dosyaya yazmadan canlı çekim testi yap")
    parser.add_argument("--delay", type=float, default=0.2, help="İstekler arası bekleme süresi (saniye)")
    args = parser.parse_args()

    ok = scrape_all(
        expected_year=args.expected_year,
        limit=args.limit,
        dry_run=args.dry_run,
        delay=args.delay,
    )
    if not ok and args.dry_run:
        sys.exit(1)


if __name__ == "__main__":
    main()
