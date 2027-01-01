const fs = require('fs');
const path = require('path');

// PHP botunun hata alması ihtimaline karşı yedek (Headless Browser) listesi
const hata_veren_ilceler = {
    "Sultanhanı": 20069,
    "Adaklı": 17889,
    "Güroymak": 17887,
    "Kestel": 17893,
    "Tavas": 17900,
    "Kelkit": 16746,
    "Babaeski": 17903,
    "Meram": 17870,
    "Sarayönü": 17874
};

const DATA_DIR = __dirname;

function sanitizeDistrictName(name) {
    const map = {
        'ç': 'C', 'ğ': 'G', 'i': 'I', 'ı': 'I', 'ö': 'O', 'ş': 'S', 'ü': 'U',
        'Ç': 'C', 'Ğ': 'G', 'İ': 'I', 'I': 'I', 'Ö': 'O', 'Ş': 'S', 'Ü': 'U'
    };
    let cleanName = name.replace(/[çğiıöşüÇĞİIÖŞÜ]/g, match => map[match]);
    cleanName = cleanName.replace(/[^A-Za-z0-9]/g, '').toUpperCase();
    return cleanName;
}

function groupByYear(entries) {
    const groups = {};
    if (!Array.isArray(entries)) return groups;
    for (const entry of entries) {
        const m = (entry.miladiTarih || '').match(/\b(20\d{2})\b/);
        if (m) {
            const y = parseInt(m[1], 10);
            if (!groups[y]) groups[y] = [];
            groups[y].push(entry);
        }
    }
    return groups;
}

function saveAtomicJson(filepath, data) {
    if (!Array.isArray(data) || data.length < 300) {
        return false;
    }
    const tmpPath = `${filepath}.tmp`;
    fs.writeFileSync(tmpPath, JSON.stringify(data, null, 4), 'utf8');
    fs.renameSync(tmpPath, filepath);
    return true;
}

async function fetchYearWithPuppeteer(browser, districtId, targetYear) {
    const context = await browser.createBrowserContext();
    const page = await context.newPage();
    await page.setUserAgent(
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
    );

    try {
        const url = `https://namazvakitleri.diyanet.gov.tr/tr-TR/${districtId}`;
        await page.goto(url, { waitUntil: 'networkidle2', timeout: 45000 });

        await Promise.all([
            page.waitForNavigation({ waitUntil: 'domcontentloaded', timeout: 30000 }),
            page.evaluate((year) => {
                const form = document.createElement('form');
                form.method = 'POST';
                form.action = window.location.href;
                const yrInput = document.createElement('input');
                yrInput.name = 'year';
                yrInput.value = year.toString();
                form.appendChild(yrInput);
                document.body.appendChild(form);
                form.submit();
            }, targetYear)
        ]);

        await page.waitForFunction(() => {
            const rows = document.querySelectorAll('#tab-2 table tbody tr');
            return rows.length > 300;
        }, { timeout: 15000 });

        const prayerData = await page.evaluate(() => {
            const rows = document.querySelectorAll('#tab-2 table tbody tr');
            const data = [];
            rows.forEach(row => {
                const columns = row.querySelectorAll('td');
                if (columns.length >= 8) {
                    data.push({
                        miladiTarih: columns[0].innerText.trim(),
                        hicriTarih: columns[1].innerText.trim(),
                        imsak: columns[2].innerText.trim(),
                        gunes: columns[3].innerText.trim(),
                        ogle: columns[4].innerText.trim(),
                        ikindi: columns[5].innerText.trim(),
                        aksam: columns[6].innerText.trim(),
                        yatsi: columns[7].innerText.trim()
                    });
                }
            });
            return data;
        });

        // Hedef yıl doğrulaması (Diyanet henüz yüklemediyse eski yılı döndürmüş olabilir)
        const hasTargetYear = prayerData.some(d => (d.miladiTarih || '').includes(String(targetYear)));
        if (!hasTargetYear || prayerData.length < 300) {
            return null;
        }
        return prayerData;
    } finally {
        await page.close();
        await context.close();
    }
}

async function scrapePrayerTimes() {
    const now = new Date();
    const istanbulTime = new Date(now.toLocaleString('en-US', { timeZone: 'Europe/Istanbul' }));
    const currentYear = istanbulTime.getFullYear();
    const currentMonth = istanbulTime.getMonth() + 1; // 1..12

    // PHP botu ile birebir aynı 2 yıllık hedef mantığı:
    // Ekim-Aralık aylarında [currentYear, currentYear + 1], Ocak-Eylül aylarında [currentYear]
    const requiredYears = [currentYear];
    if (currentMonth >= 10) {
        requiredYears.push(currentYear + 1);
    }

    // Önce gerçekten eksik yılı olan ilçe var mı kontrol et (gereksiz tarayıcı başlatma ve 2 yıllık dosyayı ezme engellenir!)
    const tasks = [];
    for (const [districtName, districtId] of Object.entries(hata_veren_ilceler)) {
        const sanitizedName = sanitizeDistrictName(districtName);
        const filename = `${sanitizedName}_${districtId}.json`;
        const filepath = path.join(DATA_DIR, filename);

        let existing = [];
        if (fs.existsSync(filepath)) {
            try {
                existing = JSON.parse(fs.readFileSync(filepath, 'utf8'));
            } catch (_) {
                existing = [];
            }
        }

        const yearGroups = groupByYear(existing);
        const missingYears = requiredYears.filter(y => !yearGroups[y] || yearGroups[y].length < 300);

        if (missingYears.length === 0) {
            console.log(`[Puppeteer] ${districtName} (${districtId}) zaten güncel (${existing.length} gün) -> ATLANDI.`);
        } else {
            tasks.push({ districtName, districtId, filename, filepath, yearGroups, missingYears });
        }
    }

    if (tasks.length === 0) {
        console.log('[Puppeteer] Tüm yedek ilçeler PHP botu tarafından güncellenmiş, ek işleme gerek yok.');
        return;
    }

    console.log(`Puppeteer başlatılıyor (${tasks.length} eksik ilçe tamamlanacak)...`);
    const puppeteer = require('puppeteer');
    const browser = await puppeteer.launch({
        headless: 'new',
        args: [
            '--no-sandbox',
            '--disable-setuid-sandbox',
            '--disable-blink-features=AutomationControlled'
        ]
    });

    try {
        for (const task of tasks) {
            const { districtName, districtId, filename, filepath, yearGroups, missingYears } = task;
            console.log(`\nİndiriliyor: ${districtName} (${districtId}) -> Eksik yıllar: ${missingYears.join(', ')}`);

            // Eski yılları arşivle, güncel yılları koru
            const preserved = {};
            for (const [yStr, days] of Object.entries(yearGroups)) {
                const y = parseInt(yStr, 10);
                if (y < currentYear) {
                    const archiveDir = path.join(DATA_DIR, String(y));
                    const archiveFile = path.join(archiveDir, filename);
                    if (!fs.existsSync(archiveFile) && days.length >= 300) {
                        fs.mkdirSync(archiveDir, { recursive: true });
                        fs.writeFileSync(archiveFile, JSON.stringify(days, null, 4), 'utf8');
                    }
                } else {
                    preserved[y] = days;
                }
            }

            let downloadedAny = false;
            for (const targetYear of missingYears) {
                try {
                    const yearData = await fetchYearWithPuppeteer(browser, districtId, targetYear);
                    if (yearData) {
                        preserved[targetYear] = yearData;
                        downloadedAny = true;
                        console.log(`  -> ${targetYear} yılı çekildi (${yearData.length} gün).`);
                    } else {
                        console.log(`  -> UYARI: ${targetYear} yılı Diyanet'ten alınamadı.`);
                    }
                } catch (err) {
                    console.log(`  -> HATA (${targetYear}): ${err.message}`);
                }
                await new Promise(r => setTimeout(r, 2500));
            }

            if (downloadedAny) {
                const sortedYears = Object.keys(preserved).map(Number).sort((a, b) => a - b);
                const combined = [];
                for (const y of sortedYears) {
                    combined.push(...preserved[y]);
                }
                if (saveAtomicJson(filepath, combined)) {
                    console.log(`  -> BAŞARILI! Toplam ${combined.length} gün kaydedildi: ${filename}`);
                }
            }
        }
    } finally {
        await browser.close();
        console.log('\nPuppeteer işlemi tamamlandı.');
    }
}

scrapePrayerTimes();
