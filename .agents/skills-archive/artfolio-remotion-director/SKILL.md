---
name: artfolio-remotion-director
description: >-
  Direct and render Artfolio V3 & V2 Reels inside Remotion. Produce silent-by-default bt709 H.264 MP4s across 4 hardware-aware render profiles (draft/standard/premium/experimental), run V3 20-format / 25-scene compositions, adapt saved Art Bot designs, and execute dual-gate Technical QA + Visual Critic verification.
---

# Artfolio Remotion Director (V3 Studio)

Türkçe iletişim kur. İzleyiciye dönük tüm ekran yazısını, müze künyesini, gönderi açıklamasını ve (yalnızca açıkça istenirse) anlatıcı metnini doğal İngilizce hazırla.

## 1. V3 Silent-First Üretim Kuralı (AFM Devre Dışı)
- **Varsayılan Çıktı:** V3 üretim hattı (`ArtfolioV3-Reel`, `scripts/v3-produce.ts`, `scripts/render-reel.ts`) **tamamen sessiz (silent-by-default / `--muted`, `requireAudio: false`)** H.264 `1080×1920` `30 fps` `bt709` MP4 üretir. Kullanıcı müziği yayın aşamasında Instagram içinden manuel seçer.
- **AFM Kısıtı Kaldırıldı:** Yeni üretimde `ARTFOLIO_AFM_ROOT` veya müzik kimliği zorunlu değildir; harici müzik API'si veya otomatik ses indirme çalıştırma. Mevcut AFM ana arşivi ve eski V2 geçmiş kayıtları salt-okunur korunur.

## 2. Donanım Duyarlı Render Profilleri (MacBook Air M2 · 16 GB RAM)
`src/v3/design-tokens.json` içindeki `renderProfiles` sözleşmesini kullan:
- **`draft`:** `scale: 0.5` (`540×960`), `crf: 26`, `concurrency: 3`, grain/3D kapalı — hızlı iterasyon için.
- **`standard`:** `scale: 1.0` (`1080×1920`), `crf: 18`, `concurrency: 3`, hafif archival grain açık, 3D kapalı — günlük üretim varsayılanı.
- **`premium`:** `scale: 1.0`, `crf: 16`, `x264Preset: slow`, `concurrency: 2`, grain + 2.5D/3D galeri aktif — vitrin ve editoryal özel seçkiler için.
- **`experimental`:** `scale: 1.0`, `crf: 17`, `concurrency: 2`, kolaj/2.5D/3D deneysel sahneler aktif.

## 3. Talebe Göre İş Akışı
| Talep | Girdi ve Karar | Tamamlanma Kanıtı |
| :--- | :--- | :--- |
| **V3 Tekil Eser veya 20 Format Üretimi** | `ArtworkIntelligence` (`innerBounds`, ROI, OKLCH) çalıştır -> `CreativeDirection` + `DiversityEngine` -> `ArtfolioV3-Reel` derle. | Doğrulanmış sessiz H.264 MP4 + Contact Sheet + `TechnicalQA` JSON (`PASS`) + `VisualCritic` (`>= 85/100`). |
| **Karşılaştırmalı Prototip (`4` Yaklaşım)** | Aynı eser için `Cinematic`, `Editorial`, `Analytical`, `Experimental` brief üret; V2 çıktısını silmeden yan yana sakla. | 4 gerçek MP4 + Artfolio Studio karşılaştırma kaydı. |
| **Art Bot Tasarım Uyarlaması** | `src/reel_handoff.py` (`CONFIRMED_PUBLIC_DOMAIN`) + `design-tokens.json` eşleştir; Astra ailesini (`gallery`, `detail`, `duet`, `poster`, `archive`, `cinema`, `colors`, `typography`) koru. | İlk kare, odak noktası ve kapanış tam-eser dönüşü doğrulanır. |
| **Geriye Dönük V2 Desteği** | Mevcut `ArtfolioV2-*` kompozisyonları ve `data/v2-*-snapshot` şemalarını kırmadan çalıştır. | `npm run validate` + V2/V3 testleri yeşil. |

Detaylı depo haritası için [references/repository-map.md](references/repository-map.md), kamera/tipografi için [references/camera-and-type.md](references/camera-and-type.md), render/QC için [references/render-and-qc.md](references/render-and-qc.md) ve kabul kriterleri için [references/acceptance.md](references/acceptance.md) dosyalarına başvur.
