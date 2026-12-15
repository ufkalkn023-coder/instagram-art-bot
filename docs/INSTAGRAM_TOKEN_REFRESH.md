# Instagram token yenileme (operatör talimatı)

Amaç: Page tokenının veri erişimi süresini yenilemek ve yeni tokenı **hiçbir yerde göstermeden** Keychain'e ve iki GitHub secret'ına yazmak. Bu talimatta ve betiğin çıktısında token değeri hiçbir zaman yer almaz. Tokenı sohbete, nota, dosyaya veya ekran görüntüsüne koyma.

Ne zaman: mevcut tokenın `data_access_expires_at` değeri **2026-12-11 21:57 UTC**. Bu tarihten önce yap.

## 1. Meta tarafı (tarayıcıda, yaklaşık 5 dakika)

1. **App ID ve App Secret**: developers.facebook.com → My Apps → Artfolio'nun bağlı olduğu uygulama (mevcut tokenın uygulaması, debug_token çıktısında görünen uygulama) → **App settings → Basic**. App ID'yi not et. App Secret için **Show** de (Facebook şifreni ister). Secret'ı hiçbir yere yapıştırma; betik soracak.
2. **Kısa ömürlü kullanıcı tokenı**: developers.facebook.com/tools/explorer (Graph API Explorer):
   - Sağ panelde **Meta App**: aynı uygulamayı seç.
   - **User or Page**: **User Token** seç.
   - **Permissions** bölümüne şu izinleri ekle:
     - `instagram_basic`
     - `instagram_content_publish`
     - `instagram_manage_insights`
     - `pages_show_list`
     - `pages_read_engagement`
     - `business_management` (mevcut tokenda da var; ekle)
     - `instagram_manage_comments` (ilk yorumda kaynak listesi için, `ARTFOLIO_FIRST_COMMENT`; yoksa yorum atılmaz, yayın etkilenmez)
   - **Generate Access Token** tıkla. Açılan Facebook giriş penceresinde **Artfolio** sayfasını ve **artfolio.db** Instagram hesabını seç, bütün izinleri onayla. Bu adım veri erişimi süresini 90 gün yeniler.
   - Access Token alanındaki kopyalama düğmesiyle tokenı panoya al. Başka hiçbir yere yapıştırma. Bu token yaklaşık 1 saat geçerli; hemen 2. adıma geç.

## 2. Betiği çalıştır (Terminal'de)

`gh` oturumunun açık olduğundan emin ol (`gh auth status`). Sonra:

```bash
cd /Users/ufuk/Developer/instagram-art-bot-push/.worktrees/publish-fix && ../../.venv/bin/python scripts/refresh_instagram_token.py
```

Betik sırasıyla şunları sorar:
- **Meta App ID**: görünür giriş (gizli değil).
- **Meta App Secret**: gizli giriş, yazarken ekranda görünmez.
- **Short-lived user token**: gizli giriş, panodan yapıştır.

Ardından betik tokenı uzun ömürlüye çevirir, `artfolio.db`'ye bağlı sayfanın Page tokenını alır ve `debug_token` özetini gösterir (geçerlilik, tür, izinler, veri erişimi bitiş tarihi). Eksik izin varsa hiçbir şey yazmadan durur.

Özet doğruysa `yes` yaz. Betik tokenı şunlara yazar (değer yalnızca stdin üzerinden geçer):
- macOS Keychain: `com.artfolio.instagram-insights.INSTAGRAM_ACCESS_TOKEN`
- GitHub secret: `INSTAGRAM_PUBLICATION_ACCESS_TOKEN` ve `INSTAGRAM_INSIGHTS_ACCESS_TOKEN`

Son olarak Keychain'den geri okuyup tekrar `debug_token` özeti basar.

Yalnızca Keychain'i güncellemek için: `--skip-github` ekle.

## 3. Bitiş kontrolü

- Son özette `valid: True`, `type: PAGE`, `missing required: none` ve `data_access_expires_at` yaklaşık 90 gün sonrası olmalı.
- GitHub secret'larının güncellenme zamanı:

```bash
gh secret list --repo ufkalkn023-coder/instagram-art-bot
```

- Panoyu temizle:

```bash
pbcopy < /dev/null
```

## Notlar

- Eski `get_long_lived_token.py` tokenı terminale düz metin yazdığı için emekliye ayrıldı ve 2026-12-13 tarihinde repodan silindi.
- Betik yayın yapmaz, zamanlayıcıya veya workflow'lara dokunmaz.
