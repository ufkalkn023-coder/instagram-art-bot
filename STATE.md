# Artfolio — STATE (tek sayfalık güncel durum)

Son güncelleme: 2026-12-09. Bu dosya koordinasyon için tek doğruluk kaynağıdır. Ayrıntı ve kanıt rapor dosyalarındadır; burada yalnızca durum, kararlar ve sıradaki işler tutulur. Kısa tut (bir sayfa).

## Hedef
Kontrollü yeniden yayın: günde 1-2 carousel, her biri Ufuk'un onayıyla. Hızlı yol, yoğun çalışmayla 2-3 gün. Otomatik yayın, görülmemiş konularda ölçülmüş >=%95 doğruluk ve bağımsız bir yayın kapısı olmadan yapılmaz.

## Mevcut durum
- Dal: refactor/artfolio-carousel-core (main'e merge yok, push yok).
- Katman 1a merge edildi (1486d90): görülmemiş konularda kesin doğruluk %61,1 -> %69,4 (holdout30).
- Katman 1b (fix/curator-layer-1b, worktree .worktrees/curator-1b) MERGE EDİLMEDİ. Görülmemiş holdout2'de kazanç yalnızca +2,7 puan; kültür kısıtı, metadata sessiz kaldığında doğru paketleri düşürüyor (Pearls, Antwerp). Teknik ve malzeme kısıtı ise genelleniyor; ileride ayrıca alınabilir.
- holdout2'de doğruluk: eski kod %55,6, 1b %58,3. En büyük hata sınıfı anahtar kelime eşleşmesi (56 yanlışın 21'i).
- Yayın kapısı bağımsız değil: holdout2'de pass alan 15 paketin 11'inde yanlış eser var.
- Kapsam: konuların %30-60'ı paket üretemiyor. Nedenler: konu engelleri ve research_only katmanı (yaklaşık 42 bin eser).
- Yaklaşık 450 bağımsız etiket var. Puanlamadaki etiket sırası için output/curation/README.md'ye bak; label_revisions_2026-12.json her zaman en sonda.
- Tasarım lab TAMAMLANDI ve Ufuk 2026-12-08'de seçimini yaptı: 30 iç slayt tasarımı (A, B, C aileleri ve adaptif N2), kodda src/editorial_slides/ (89de1cd), seçim kaydı output/design_lab_v1/delivery/owner_selection_2026-12-08.json.
- 2026-12-09: integration/launch-prep refactor'a merge edildi (a1da402; yedek dal backup/carousel-core-pre-launch-prep-2026-12-09). İçerik: geçmiş uyumluluğu, hakem inceleme bayrağı (v3), 30 iç slayt tasarımının Studio entegrasyonu, caption olgu kontrolü, K1, K2, Studio rozet düzeltmesi. Rapor: output/launch_prep_2026-12/stock/REPORT.md.

## Kararlar
- Deterministik seçici kurallarına yeni katman eklenmiyor (tavana ulaşıldı). Sıradaki kaldıraç model hakemi.
- Model hakemi deneyi onaylandı: tavan 1,00 USD, çevrimdışı, mevcut etiketlere karşı ölçülecek. Prompt yalnızca geliştirme etiketlerinde ayarlanır; holdout2 etiketleri test için bir kez kullanılır.
- Ufuk etiket kontrolü yapmayacak. Hakem ile etiketlerin çeliştiği vakalar birlikte incelenecek.
- Model: Kota kısıtı yok (Ufuk, 2026-12-09); varsayılan Claude Opus. Paralel ve bağımsız işlerde AGY kullanılabilir. Devretme, görevde açıkça belirtilirse yapılır (AGENTS.md 6. bölüm).
- K1 Atıf belirsizliği (Ufuk, 2026-12-09, PREF-017): müze kaydındaki "(?)" işareti künyede AYNEN korunur (Faz 10'daki düşürme kararını geçersiz kılar); caption metninde belirsizlik doğal dille ifade edilir ("attributed to", "the attribution remains uncertain"). Caption olgu kontrolü işaretin düşmesini kesin hata sayar (uygulandı, c38bafc).
- K2 Kapak (Ufuk, 2026-12-09, PREF-018): sy_generative_form ailesi devre dışı (config.COVER_DISABLED_FAMILIES, bd57fcf); orijinal eserin üzerine süsleme eklenmez. Benzer davranışlı tasarımlar raporda listelendi, kapatılmadı.
- K3 Bütçe (Ufuk, 2026-12-09, PREF-019): yalnızca bu stok üretimi için ücretli Gemini onayı, toplam sınır 1,50 USD (1,35'te dur). Kalıcı onay değildir.
- K4 Başlık uyumu (Ufuk, 2026-12-09, PREF-020): konu terimi kapak başlığında, alt başlıkta VEYA künyede geçiyorsa title_content_alignment geçer; hiçbirinde yoksa bloklar. Konudan kopuk, yanıltıcı, tık tuzağı başlık yasağı sürer.
- K5 Yasaklı terimler (Ufuk, 2026-12-09, PREF-021): gerçek AI klişeleri kalır; nötr işlev ifadeleri ve gerçek anlamı olan bağlama bağlı kelimeler (journey, realm) çıkar; kategorisi belirsiz terimler kalır ve raporda işaretlenir.
- K6 Hakem önbelleği (Ufuk, 2026-12-09, PREF-022): data/production/selection_judge_cache.jsonl kalır; hash karşılaştırmasında değişmesine izin verilen dosyalardandır, git'e girmez.
- K7 Müze başlığında uzun tire (Ufuk, 2026-12-09, PREF-023): künye ve plakada " — " ve "—" görüntülemede ", " olur; ham veri değişmez; "(?)" kuralı (K1) sürer.
- K8 Malzeme/görsel nitelik konuları (Ufuk, 2026-12-09, PREF-024): konuyu görsel taşıyamayan çizim ve kalem eserleri elenir (Pearls'teki Isaac Fuller çizimi çıkar).
- K9 Kültürler arası konular (Ufuk, 2026-12-09, PREF-025): başlıkta "across cultures" veya eşdeğeri varsa en az 3 farklı kültür bölgesinden eser.
- Ölçüm döngüsü pahalı. Küçük değişiklikleri toplayıp tek seferde ölç.

## Sıradaki işler (hızlı yol)
1. Model hakemi deneyi (Opus Medium) -> output/curation/judge_2026-12/
2. Paralel (2026-12-09 05:15'te başlatıldı): yayın hattı doğrulaması, hakemin inceleme bayrağı olarak entegrasyonu (feat/judge-review-flag), konu havuzu denetimi (output/curation/pool_audit_2026-12/). Sonra: caption olgu kontrolü.
3. Hakem deneyi tamamlandı (test: yanlış yakalama %66,1, doğru eleme %15; yalnızca inceleme bayrağı olarak kullanılacak). Seçilen 30 slayt tasarımının Studio'ya entegrasyonu. Konu havuzu v2 (eserden konuya, eski havuz arşiv olarak kalır) pilotu, denetimden sonra.
4. Stok (2026-12-09, K3 bütçesiyle, harcama 1,175 USD): Studio'da 25 taslak, 20'si yayın kapısından geçiyor ve Ufuk'un onayını bekliyor; 5'i bloklu (Pearls ve Narcissus: tarihsiz eser, 1884 ve Persian: şablon caption, Bread & Wine: editoryal QA). Hiçbiri onaylanmadı veya kuyruğa gönderilmedi. Liste ve ilk 12 sıra önerisi: output/launch_prep_2026-12/stock/INDEX.md. Takip: seçici tarihsiz eser kabul ediyor, ön kontrol sonra blokluyor (missing_credit_metadata:year).
4b. Tur 3 (2026-12-09, harcama 0,2941 USD): K4 ve K5 uygulandı; seçiciye kültür, teknik, dönem ve baskı kopyası kısıtları eklendi (ecc6260, çevrimdışı denemede uyumsuz eser 12 -> 1). 7 paket yenilendi, yeni taslakların 7'si de yayın kapısından geçiyor (eski taslaklar duruyor). Narcissus yenisinde yedek seçim 2 konu dışı eser getirdi, Persian yenisinde 2 eser 'bahçe' değil (hakem uyarısı). Rapor ve yeni ilk 12 önerisi: output/launch_prep_2026-12/round3/REPORT_round3.md. Hiçbiri onaylanmadı.
4c. Tur 4 (2026-12-09, harcama 0,1326 USD): model hakemi artık seçimin içinde, yedekler dahil her yolda (f7459c0). K8/K9 seçicide (4a4b1ea). Onaylanabilirlik = yayın kapısı + onay engelleri: hakem veya kapak iddiası incelemesi (sahibi gerekçe yazarak geçer), eski kural damgası ('Kapıyı Yeniden Hesapla' ile model çağrısız düzelir) ve eski taslak işareti (126ee6e, f694900, 979f2ce, 0d39dfe). Yeni taslaklar: Narcissus pkg-33f50a8c, Pearls pkg-3e8298a8, Flowers pkg-fe987eba (üçü de temiz). Persian yenilenemedi: hakemden sonra 4/6 bahçe eseri kaldı. 9 eski taslak 'yerine yenisi geldi' olarak işaretlendi (silme yok). Bu turdan önce kaydedilmiş kapı sonuçları Studio'da 'ESKİ' görünür. Rapor ve ilk 12: output/launch_prep_2026-12/round4/REPORT_round4.md. Hiçbiri onaylanmadı.
5. Ufuk'un onayı ve hesabın yeniden başlatılması

## Açık konular
- 1b'deki Scorel vakası (rijksmuseum_SK-A-372, "made in dutch" ile tamamen ret): olası hata.
- Metadata kalitesi: NGA'da kültür alanı yok; Städel ve jpsearch koleksiyon varsayılanı yazıyor; bu değerler düşük güvenli bilgi olarak işaretlenmeli.
- Geçici worktree: .worktrees/eval-old2 (kaldırılabilir).
- Yedek eser sorunu (EXP-BOT-088) tur 4'te hakemin seçime girmesiyle kapandı (EXP-BOT-089). Hakem önbelleğinde kaydı olmayan eserler çevrimdışı modda dışlanmaz. selection_judge_cache.jsonl tur 3'te canlı hakem tarafından oluşturuldu (korunan dosya listesinde, önceden yoktu).
- Temizlik (Ufuk onayı, 2026-12-09): yanlış --kb-root ile oluşan kopya KB dosyaları (output/launch_prep_2026-12/stock/cl_misplaced_wrong_kb_root/, EXP-BOT-076..080 kopyaları; asılları knowledge/ altında) silindi. Klasör output/ altında olduğu için git'te izlenmiyordu.
- Zamanlayıcı: instagram_bot.yml ("Instagram Art Bot Scheduler") Ufuk tarafından 2026-12-09'da devre dışı bırakıldı (gh workflow disable). Yayına geçerken bilinçli olarak `gh workflow enable instagram_bot.yml` ile açılacak. main dalı onaysız auto modda; refactor main'e alınmadan açılmamalı.
- TOKEN: 2026-12-09'da Ufuk tarafından güvenli betikle (scripts/refresh_instagram_token.py, dal fix/publish-history-compat) yenilendi; Keychain ve iki GitHub secret güncellendi, veri erişimi yaklaşık 90 gün uzadı (Mart 2027 civarı). Bir sonraki yenileme bitişten en az 1 hafta önce yapılmalı.
- refactor dalı üretimdeki eski story kayıtlarını reddediyor; düzeltme aynı dalda yapılıyor.

## Kalıcı sınırlar
Ufuk'un açık onayı olmadan: main merge, push, deploy, yayın, zamanlayıcı, ücretli API çağrısı, dosya veya kayıt silme, üretim veritabanına yazma, mevcut bilgi tabanı kayıtlarını değiştirme, Ufuk adına tercih kaydetme yasaktır.
