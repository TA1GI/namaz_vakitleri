<?php
// =============================================================
// KURBAN BAYRAMI NAMAZ VAKTİ OTOMASYON BOTU (PHP YEDEK / MANUEL ARACI)
// =============================================================
// Not: GitHub Actions otomasyonu artık Python tabanlı
// `scripts/scrape_kurban_bayrami.py` üzerinden çalışmaktadır.
// Bu PHP betiği manuel PHP çalıştırmalarıyla geriye dönük uyumluluk
// için 869 ilçelik bağımsız liste, ön kontrol (pre-flight) ve atomik
// kayıt korumasıyla güncellenmiştir.
// =============================================================

@set_time_limit(0);
ignore_user_abort(true);
date_default_timezone_set('Europe/Istanbul');

$repo_root = __DIR__;
$bayram_file = $repo_root . '/bayram_namazi.json';
$expected_year = (int)date('Y');

// 869 ilçelik tam listeyi locations_data.py veya namaz_vakitleri_bot.php'den bağımsız oku
function loadAllDistrictIds($repo_root, $bayram_file) {
    $bot_file = $repo_root . '/namaz_vakitleri_bot.php';
    if (file_exists($bot_file)) {
        $content = file_get_contents($bot_file);
        if (preg_match('/\$locations_json\s*=\s*\'(\{[\s\S]*?\})\';/', $content, $m)) {
            $locs = json_decode($m[1], true);
            if (is_array($locs)) {
                $ids = [];
                foreach ($locs as $districts) {
                    foreach ($districts as $id) {
                        $ids[] = (string)$id;
                    }
                }
                if (count($ids) >= 869) {
                    return array_values(array_unique($ids));
                }
            }
        }
    }
    if (file_exists($bayram_file)) {
        $bd = json_decode(file_get_contents($bayram_file), true);
        if (is_array($bd) && count($bd) > 0) {
            return array_map('strval', array_keys($bd));
        }
    }
    return [];
}

function fetchPageHtml($district_id) {
    $url = "https://namazvakitleri.diyanet.gov.tr/tr-TR/{$district_id}";
    $ch = curl_init($url);
    $headers = [
        'User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
        'Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Referer: https://namazvakitleri.diyanet.gov.tr/',
        'Connection: keep-alive'
    ];
    curl_setopt($ch, CURLOPT_RETURNTRANSFER, true);
    curl_setopt($ch, CURLOPT_FOLLOWLOCATION, true);
    curl_setopt($ch, CURLOPT_TIMEOUT, 20);
    curl_setopt($ch, CURLOPT_HTTPHEADER, $headers);
    curl_setopt($ch, CURLOPT_SSL_VERIFYPEER, false);

    $response = curl_exec($ch);
    $http_code = curl_getinfo($ch, CURLINFO_HTTP_CODE);
    curl_close($ch);
    return ($http_code === 200) ? $response : false;
}

function parseKurbanInfo($html) {
    if (!$html || strpos($html, 'data-bayram="none"') !== false) {
        return null;
    }
    if (preg_match('/data-bayram="kurban".*?bayram-info-value-top">([^<]+)<\/span>.*?bayram-info-value-top">([\d:]+)[^<]*<\/span>/is', $html, $matches)) {
        $tarih = trim(preg_replace('/\s+/', ' ', html_entity_decode($matches[1], ENT_QUOTES, 'UTF-8')));
        $vakit = trim($matches[2]);
        if (substr_count($vakit, ':') === 2) {
            $vakit = substr($vakit, 0, 5);
        }
        return ['kurban' => $vakit, 'kurban_tarih' => $tarih];
    }
    return null;
}

function saveAtomicJson($filepath, $data) {
    $tmp = $filepath . '.tmp';
    $json = json_encode($data, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE);
    if ($json !== false && file_put_contents($tmp, $json) !== false) {
        rename($tmp, $filepath);
        return true;
    }
    return false;
}

// 1. Ön Kontrol (Pre-flight): Diyanet henüz yayınlamadıysa 869 istek atmadan temiz çık
echo "🔎 Ön kontrol: Diyanet Kurban Bayramı vakitleri kontrol ediliyor ($expected_year)...\n";
$probe9206 = parseKurbanInfo(fetchPageHtml('9206'));
$probe9535 = parseKurbanInfo(fetchPageHtml('9535'));

if (!$probe9206 || !$probe9535) {
    echo "ℹ️ Diyanet henüz Kurban Bayramı namaz vakitlerini yayınlamamış (data-bayram='none'). İşlem atlandı.\n";
    exit(0);
}
if (strpos($probe9206['kurban_tarih'], (string)$expected_year) === false) {
    echo "ℹ️ Sayfadaki yıl hedef yılla ($expected_year) eşleşmiyor ({$probe9206['kurban_tarih']}). İşlem atlandı.\n";
    exit(0);
}

$district_ids = loadAllDistrictIds($repo_root, $bayram_file);
$total = count($district_ids);
if ($total === 0) {
    echo "❌ İlçe ID listesi yüklenemedi.\n";
    exit(1);
}

$bayram_data = [];
if (file_exists($bayram_file)) {
    $decoded = json_decode(file_get_contents($bayram_file), true);
    if (is_array($decoded)) {
        $bayram_data = $decoded;
    }
}

echo "📋 Toplam $total ilçe ID'si hazır. Diyanet'ten Kurban Bayramı vakitleri çekiliyor...\n\n";

$success = 0;
$errors = 0;
$consecutive_errors = 0;

foreach ($district_ids as $idx => $district_id) {
    $num = $idx + 1;
    echo "[$num/$total] İlçe $district_id ... ";

    $info = parseKurbanInfo(fetchPageHtml($district_id));
    if ($info && strpos($info['kurban_tarih'], (string)$expected_year) !== false) {
        if (!isset($bayram_data[$district_id]) || !is_array($bayram_data[$district_id])) {
            $bayram_data[$district_id] = [];
        }
        $bayram_data[$district_id]['kurban'] = $info['kurban'];
        $bayram_data[$district_id]['kurban_tarih'] = $info['kurban_tarih'];

        echo "✅ {$info['kurban']}\n";
        $success++;
        $consecutive_errors = 0;
    } else {
        echo "❌\n";
        $errors++;
        $consecutive_errors++;
    }

    if ($num % 100 === 0 && $success > 0) {
        saveAtomicJson($bayram_file, $bayram_data);
        echo "--- Ara kayıt yapıldı ($num/$total) ---\n";
    }

    if ($consecutive_errors >= 15) {
        echo "\n❌ Üst üste 15 hata! Muhtemelen IP banı. Durduruluyor.\n";
        if ($success > 0) {
            saveAtomicJson($bayram_file, $bayram_data);
        }
        exit(1);
    }

    usleep(200000);
}

if ($success > 0) {
    saveAtomicJson($bayram_file, $bayram_data);
}

echo "\n" . str_repeat('=', 50) . "\n";
echo "✅ İşlem Tamamlandı!\n";
echo "   Başarılı: $success / $total\n";
echo "   Hata: $errors\n";
echo "   Kaydedildi: bayram_namazi.json\n";
echo str_repeat('=', 50) . "\n";
?>
