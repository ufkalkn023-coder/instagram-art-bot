# Artfolio Cover Lab V1 — Kullanım Talimatı

Cover Lab, ana Artfolio deposuna ve mevcut otomatik karusel üreticisine dokunmadan izole `feat/cover-lab-v1` Git worktree'si içinde çalışır.

## 1. Cover Lab Studio Arayüzünü Açma

Terminalde şu komutu çalıştır:

```bash
cd /Users/ufuk/Developer/instagram-art-bot-push/.worktrees/cover-lab-v1
python3 scripts/cover_lab.py serve --port 38146
```

Tarayıcı otomatik açılır (açılmazsa şu adrese git):

- `http://127.0.0.1:38146/cover-lab`

Arayüzde yapabileceklerin:
- **Otomatik Konu / Manuel Konu Girişi:** Boş bırakıp "Otomatik Konu"ya basabilir veya kendi konunu, İngilizce kapak başlığını ve sanatçı adını yazabilirsin.
- **4 Farklı Seçenek:** Aynı konu için 4 farklı tasarım ailesi, palet ve kompozisyon üretip doğrudan **Karşılaştır** sekmesinde yan yana inceleyebilirsin.
- **Instagram Profil Grid:** Modern `3:4` ve klasik `1:1` kırpma önizlemelerinde `@artfolio.db` profil akışını canlı kontrol edebilirsin.
- **Beğeni, Puan, Favori ve Geri Bildirim:** Herhangi bir kapağa verdiğin beğeni/beğenmeme, 1–5 yıldız ve kısa not anında İkinci Beyin ağırlıklarına işlenir ve bir sonraki üretim kararlarını etkiler.
- **Tam Boy İnceleme & PNG İndirme:** Herhangi bir kapağa tıklayıp Kreatif Direktör kararlarını, APCA kontrast ve DOM taşma ölçümlerini görebilir, `1080×1350 PNG` olarak indirebilirsin.

## 2. Komut Satırından Hızlı Üretim

```bash
# Otomatik Kreatif Direktör ile tek kapak üret
python3 scripts/cover_lab.py generate --topic "Solitude in Empty Rooms" --artist "Hammershøi"

# Aynı konu için 4 farklı tasarım yönelimi üret
python3 scripts/cover_lab.py generate --topic "Light and Shadow" --artist "Caravaggio" --options 4

# Sistem, eser kütüphanesi ve İkinci Beyin durumunu gör
python3 scripts/cover_lab.py status
```

## 3. Üretilen Prototipleri Finder'da Açma

```bash
open -R /Users/ufuk/Developer/instagram-art-bot-push/.worktrees/cover-lab-v1/output/cover_lab/contact_sheet_all_covers.png
```
