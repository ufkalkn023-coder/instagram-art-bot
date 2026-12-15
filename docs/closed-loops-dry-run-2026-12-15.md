# Closed loops dry runs, 2026-12-15

Read-only runs on the R2 history (48 publications), 259 Insights snapshots and the R2 queue manifest (26 READY carousels), copied 2026-12-15. No publication, no model call.

## Öğrenme seçimi kuru çalıştırma · son 30 gün

Autopilot çalıştırması (onaylı paketli): 2 · Sırası değişecek olan: 0
Karar türleri: baseline 24
Bugünkü carousel modeli: 27 yayın, güven 0.0223, baseline 48.89. Kanıtlı sayılma eşiği: tahmin güveni ≥ 0.3.

Flag açık olsaydı son dönemdeki hiçbir çalıştırmanın paket sırası değişmezdi: hiçbir konu kanıtlı eşiği geçmiyor, bu yüzden planlayıcı bugünkü sırayı aynen koruyor.

### Çalıştırmalar

| Zaman (UTC) | Model yayın / güven | Gerçek sıra | Öğrenmeyle sıra |
| --- | --- | --- | --- |
| 2026-12-13T03:08 | 25 / 0.0197 | series_barok_01 → series_goya_04 → artist_focus_johannes_vermeer → series_barok_03 → bio_cassatt_japanese_prints → bio_degas_opera_backstage → artist_focus_canaletto → series_dans_02 → bio_holbein_henry_viii_court → series_minyatur_03 → bio_rembrandt_late_portraits → artist_focus_jacques_louis_david → bio_monet_normandy_coast → artist_focus_sandro_botticelli → artist_focus_georges_seurat → bio_van_gogh_arles_sun → artist_focus_edouard_manet → artist_hokusai_waves_peaks → artist_focus_peter_paul_rubens → artist_focus_pierre_auguste_renoir → series_renk_08 | aynı |
| 2026-12-13T11:29 | 25 / 0.0196 | artist_focus_johannes_vermeer → series_dans_02 → series_minyatur_03 | aynı |

### Bugün modelin en güçlü özellikleri (en az 2 gözlem)

| Özellik | Gözlem | Gözlenen puan | Shrink sonrası | Güven |
| --- | --- | --- | --- | --- |
| publication_format:carousel | 27 | 48.9 | 48.9 | 0.0437 |
| previous_post_spacing_bucket:12h_plus | 26 | 48.8 | 48.9 | 0.0414 |
| semantic_family:other | 23 | 49.2 | 48.9 | 0.0385 |
| museum:art institute of chicago | 25 | 48.7 | 48.9 | 0.0375 |
| source:aic | 25 | 48.7 | 48.9 | 0.0375 |
| region:europe | 24 | 48.9 | 48.9 | 0.0364 |
| period_or_style:1800s | 20 | 49.1 | 48.9 | 0.0315 |
| dominant_color:orange | 21 | 48.2 | 48.9 | 0.0306 |
| region:north_america | 20 | 49.4 | 48.9 | 0.0298 |
| museum:cleveland museum of art | 19 | 48.8 | 48.9 | 0.0280 |
| source:cleveland | 19 | 48.8 | 48.9 | 0.0280 |
| museum:rijksmuseum, amsterdam | 17 | 49.1 | 48.9 | 0.0274 |

## Müze etiketi kuru çalıştırma

Hazır carousel: 26 · Caption satırı eklenecek: 9 · Konum etiketi eklenecek: 0

| Paket | Müzeler (eser) | Konum | Caption sonuna eklenecek satır |
| --- | --- | --- | --- |
| dc9d2542 | National Gallery of Art (5) | yok | (eklenmez) |
| ab6515f3 | Minneapolis Institute of Art (2); Cleveland Museum of Art (2); Art Institute of Chicago (1) | yok | (eklenmez) |
| 8cfbb06f | Musée d'Orsay (1); Tate Britain (3); National Gallery, London (1) | yok | Collections: @tate, @nationalgallery |
| 759c539a | National Gallery of Art (5) | yok | (eklenmez) |
| 6bf2ef4e | Musée du Louvre (2); National Gallery of Art (3) | yok | Collection: @museelouvre |
| 042d3f23 | The Metropolitan Museum of Art (3); National Gallery of Art (3) | yok | (eklenmez) |
| 1036f989 | The Metropolitan Museum of Art (5) | yok | (eklenmez) |
| fe406e90 | Minneapolis Institute of Art (1); Cleveland Museum of Art (1); National Gallery of Art (1); Art Institute of Chicago (2) | yok | (eklenmez) |
| 657f7f2d | Art Institute of Chicago (2); National Gallery of Art (3) | yok | (eklenmez) |
| 51d7f166 | Städel Museum (1); National Gallery of Art (3); Art Institute of Chicago (2) | yok | Collection: @staedelmuseum |
| c5293814 | The Metropolitan Museum of Art (1); Städel Museum (1); Cleveland Museum of Art (2); Art Institute of Chicago (2) | yok | Collection: @staedelmuseum |
| 0c52548e | Städel Museum (2); National Gallery of Art (2) | yok | Collection: @staedelmuseum |
| bddd4413 | The Metropolitan Museum of Art (1); Art Institute of Chicago (1); Cleveland Museum of Art (1); Rijksmuseum (1); National Gallery of Art (1); Minneapolis Institute of Art (1) | yok | Collection: @rijksmuseum |
| dad74e3d | Cleveland Museum of Art (4); The Walters Art Museum (1) | yok | (eklenmez) |
| 5ac6e6c9 | Art Institute of Chicago (3); Städel Museum (1); National Gallery of Art (2) | yok | Collection: @staedelmuseum |
| 8c15408b | National Gallery of Art (3); Städel Museum (1); Cleveland Museum of Art (1) | yok | Collection: @staedelmuseum |
| 7011019f | Art Institute of Chicago (5); Minneapolis Institute of Art (1) | yok | (eklenmez) |
| d0a086f5 | Art Institute of Chicago (2); Minneapolis Institute of Art (1); Cleveland Museum of Art (2) | yok | (eklenmez) |
| 5c2b78c9 | Art Institute of Chicago (6) | yok | (eklenmez) |
| eebbfacd | Art Institute of Chicago (6) | yok | (eklenmez) |
| 6e13424f | Art Institute of Chicago (5) | yok | (eklenmez) |
| 18bfe4aa | Art Institute of Chicago (5); Cleveland Museum of Art (1) | yok | (eklenmez) |
| 6fc64b4a | Minneapolis Institute of Art (2); The Walters Art Museum (1); Cleveland Museum of Art (1) | yok | (eklenmez) |
| f4de1515 | The Metropolitan Museum of Art (2); Städel Museum (1); National Gallery of Art (2) | yok | Collection: @staedelmuseum |
| 52c74208 | Minneapolis Institute of Art (5) | yok | (eklenmez) |
| a4594e3a | Cleveland Museum of Art (5) | yok | (eklenmez) |

Eşlemesi doğrulanmamış müzeler (paket sayısı): Art Institute of Chicago 13, National Gallery of Art 12, Cleveland Museum of Art 10, Minneapolis Institute of Art 7, The Metropolitan Museum of Art 5, The Walters Art Museum 2, Musée d'Orsay 1
