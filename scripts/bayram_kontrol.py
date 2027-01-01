#!/usr/bin/env python3
"""
Bayram Namazı Kontrol ve Otomasyon Master Scripti
=================================================
Her gece GitHub Actions tarafından çalıştırılır.
1. ARNAVUTKOY_9535.json (730 günlük veri) içinden yaklaşan Ramazan (1 Şevval)
   ve Kurban (10 Zilhicce) bayramlarının miladi tarihlerini Türkiye saatine (UTC+3) göre bulur.
2. Bayrama 15 gün veya daha az kalmışsa (veya --force parametresi verilmişse)
   ve o yılın bayram verisi henüz tam (850+ ilçe) çekilmemişse ilgili scraper'ı başlatır.
3. Herhangi bir çekim yapılmadıysa 30 günde bir ping.txt güncelleyerek GitHub Actions cron'unu canlı tutar.
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)

ARNAVUTKOY_FILE = os.path.join(REPO_ROOT, "ARNAVUTKOY_9535.json")
BAYRAM_JSON_FILE = os.path.join(REPO_ROOT, "bayram_namazi.json")
PING_FILE = os.path.join(REPO_ROOT, "ping.txt")

RAMAZAN_SCRAPER = os.path.join(SCRIPT_DIR, "scrape_bayram_namazi.py")
KURBAN_SCRAPER = os.path.join(SCRIPT_DIR, "scrape_kurban_bayrami.py")

TR_TZ = timezone(timedelta(hours=3))

TURKISH_MONTHS = {
    "Ocak": 1, "Şubat": 2, "Mart": 3, "Nisan": 4,
    "Mayıs": 5, "Haziran": 6, "Temmuz": 7, "Ağustos": 8,
    "Eylül": 9, "Ekim": 10, "Kasım": 11, "Aralık": 12,
}


def parse_turkish_date(date_str: str):
    """'20 Mart 2026 Cuma' -> date(2026, 3, 20)"""
    try:
        parts = date_str.strip().split()
        if len(parts) < 3:
            return None
        day = int(parts[0])
        month = TURKISH_MONTHS.get(parts[1])
        year = int(parts[2])
        if not month:
            return None
        return datetime(year, month, day).date()
    except Exception as exc:
        print(f"Tarih ayrıştırma hatası ('{date_str}'): {exc}")
        return None


def is_exact_hicri_day(hicri_str: str, day_num: str, month_prefix: str) -> bool:
    """'1 Şevval 1448' -> True, '11 Şevval 1448' -> False."""
    tokens = hicri_str.strip().split()
    return len(tokens) >= 2 and tokens[0] == day_num and tokens[1].startswith(month_prefix)


def get_upcoming_bayram_dates(today_date):
    """730 günlük Arnavutköy JSON içinden bugünden itibaren en yakın Ramazan ve Kurban Bayramı tarihlerini bulur."""
    if not os.path.exists(ARNAVUTKOY_FILE):
        print(f"❌ Hata: Referans dosya bulunamadı: {ARNAVUTKOY_FILE}")
        return None, None

    with open(ARNAVUTKOY_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    upcoming_ramazan = None
    upcoming_kurban = None

    for entry in data:
        hicri = entry.get("hicriTarih", "")
        miladi = entry.get("miladiTarih", "")

        if is_exact_hicri_day(hicri, "1", "Şevval"):
            d = parse_turkish_date(miladi)
            if d and d >= today_date and (upcoming_ramazan is None or d < upcoming_ramazan):
                upcoming_ramazan = d
        elif is_exact_hicri_day(hicri, "10", "Zilhicce"):
            d = parse_turkish_date(miladi)
            if d and d >= today_date and (upcoming_kurban is None or d < upcoming_kurban):
                upcoming_kurban = d

    return upcoming_ramazan, upcoming_kurban


def check_if_data_exists(target_year: int, check_type: str, min_districts: int = 850) -> bool:
    """bayram_namazi.json içinde hedef yılın verisi en az min_districts ilçe için eksiksiz var mı kontrol eder."""
    if not os.path.exists(BAYRAM_JSON_FILE):
        return False

    try:
        with open(BAYRAM_JSON_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return False

    if not isinstance(data, dict) or len(data) < min_districts:
        return False

    year_str = str(target_year)
    valid_count = 0
    for entry in data.values():
        if not isinstance(entry, dict):
            continue
        if check_type == "ramazan":
            if entry.get("ramazan") and year_str in entry.get("tarih", ""):
                valid_count += 1
        elif check_type == "kurban":
            if entry.get("kurban") and year_str in entry.get("kurban_tarih", ""):
                valid_count += 1

    return valid_count >= min_districts


def update_ping(dry_run: bool = False):
    """GitHub Actions zamanlayıcısının pasife düşmemesi için 30 günde bir ping.txt günceller."""
    now_tr = datetime.now(TR_TZ)
    need_ping = False

    if not os.path.exists(PING_FILE):
        need_ping = True
    else:
        try:
            with open(PING_FILE, "r", encoding="utf-8") as f:
                content = f.read().strip()
            if content.startswith("Last keep-alive ping: "):
                date_str = content.replace("Last keep-alive ping: ", "").strip()
                last_ping_dt = datetime.strptime(date_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TR_TZ)
                if (now_tr - last_ping_dt).days > 30:
                    need_ping = True
            else:
                need_ping = True
        except Exception as exc:
            print(f"Ping dosyası okuma uyarısı: {exc}")
            need_ping = True

    if need_ping:
        if dry_run:
            print("🧪 [DRY-RUN] ping.txt 30 günü aşmış, güncellenecekti.")
        else:
            print("🔄 Repo aktifliğini korumak için ping.txt güncelleniyor...")
            with open(PING_FILE, "w", encoding="utf-8", newline="\n") as f:
                f.write(f"Last keep-alive ping: {now_tr.strftime('%Y-%m-%d %H:%M:%S')}\n")
    else:
        print("✅ ping.txt güncel (30 günden yeni).")


def run_scraper(script_path: str, target_year: int, dry_run: bool = False, limit: int = 0) -> bool:
    cmd = [sys.executable, script_path, "--expected-year", str(target_year)]
    if dry_run:
        cmd.append("--dry-run")
    if limit > 0:
        cmd.extend(["--limit", str(limit)])
    res = subprocess.run(cmd, cwd=REPO_ROOT)
    return res.returncode == 0


def main():
    parser = argparse.ArgumentParser(description="Bayram Namazı Otomasyon Kontrolcüsü")
    parser.add_argument(
        "--force",
        choices=["auto", "ramazan", "kurban"],
        default="auto",
        help="Tarih penceresini beklemeden zorunlu çekim tetikle",
    )
    parser.add_argument("--window-days", type=int, default=15, help="Bayrama kaç gün kala tarama başlasın (varsayılan: 15)")
    parser.add_argument("--dry-run", action="store_true", help="Dosya yazmadan kontrol ve test yap")
    parser.add_argument("--limit", type=int, default=0, help="Test amaçlı çekilecek ilçe sınırı")
    args = parser.parse_args()

    now_tr = datetime.now(TR_TZ)
    today_date = now_tr.date()
    print(f"=== BAYRAM KONTROL VE OTOMASYON SİSTEMİ ({now_tr.strftime('%Y-%m-%d %H:%M:%S')} TSİ) ===")

    ramazan_date, kurban_date = get_upcoming_bayram_dates(today_date)
    action_taken = False

    # 1. Ramazan Bayramı Kontrolü
    if ramazan_date:
        days_to_ramazan = (ramazan_date - today_date).days
        r_year = ramazan_date.year
        print(f"🌙 Yaklaşan Ramazan Bayramı ({ramazan_date.isoformat()}): {days_to_ramazan} gün kaldı.")

        if args.force == "ramazan" or (args.force == "auto" and 0 <= days_to_ramazan <= args.window_days):
            if args.force == "ramazan" or not check_if_data_exists(r_year, "ramazan"):
                print(f"-> {r_year} Ramazan Bayramı verisi çekiliyor...")
                run_scraper(RAMAZAN_SCRAPER, r_year, dry_run=args.dry_run, limit=args.limit)
                action_taken = True
            else:
                print(f"-> {r_year} Ramazan Bayramı verisi zaten eksiksiz mevcut. İşlem atlanıyor.")
    else:
        print("⚠️ Referans vakit dosyasında yaklaşan Ramazan Bayramı bulunamadı!")

    # 2. Kurban Bayramı Kontrolü
    if kurban_date:
        days_to_kurban = (kurban_date - today_date).days
        k_year = kurban_date.year
        print(f"🐑 Yaklaşan Kurban Bayramı ({kurban_date.isoformat()}): {days_to_kurban} gün kaldı.")

        if args.force == "kurban" or (args.force == "auto" and 0 <= days_to_kurban <= args.window_days):
            if args.force == "kurban" or not check_if_data_exists(k_year, "kurban"):
                print(f"-> {k_year} Kurban Bayramı verisi kontrol ediliyor / çekiliyor...")
                run_scraper(KURBAN_SCRAPER, k_year, dry_run=args.dry_run, limit=args.limit)
                action_taken = True
            else:
                print(f"-> {k_year} Kurban Bayramı verisi zaten eksiksiz mevcut. İşlem atlanıyor.")
    else:
        print("⚠️ Referans vakit dosyasında yaklaşan Kurban Bayramı bulunamadı!")

    if not action_taken:
        print("Bugün herhangi bir bayram çekimi tetiklenmedi. Ping durumu kontrol ediliyor...")
        update_ping(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
