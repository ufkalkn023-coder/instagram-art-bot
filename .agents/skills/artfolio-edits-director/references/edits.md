# Instagram Edits ve MCP

## Başlangıç ve doğrulama

Mevcut Edits sunucusunu kullan. `appState`, `getCapabilities` ve canlı araç şemalarını kontrol et. Geçiş, efekt, filtre, tipografi ve benzeri katalogları ihtiyaca göre sorgula. Ana ekranda proje araçları, düzenleyicide timeline araçları görünür. Hesap, bölge, uygulama sürümü ve ekran durumuna bağlı özellikleri tekrar kontrol et. Kurulum veya kimlik doğrulama hatasında erişim eksiğini bildir. Token’ı loglara veya teslim paketine yazma.

Test için gerekirse ayrı bir geçici proje aç. Aktif kullanıcının açık ve kaydedildiği belirsiz projesini geçici test için kapatma. Testleri kısa ham materyalle yap. Uygulama durumunu işlemden sonra yeniden oku ve gerektiğinde belirli zamanlardan kare al. İşlem yanıtının başarılı olması, görsel değişikliğin veya dışa aktarılan sesin kanıtı değildir.

## Başlangıç yetenek haritası

Gözlem 4 Aralık 2026 tarihinde Edits Mac 457.0.0 ve MCP yetenek şeması `2026.10.19-1` ile yapıldı. Meta’nın açıkladığı özellikler, çalışılan masaüstü sürümüne veya hesaba aynen yansımayabilir.

| Alan | Edits uygulaması | Mac MCP başlangıç gözlemi |
| --- | --- | --- |
| Proje, timeline ve kesim | Projeler ve kare hassasiyetinde klip düzenleme | `projects`, `state`, `clips`, `tracks` ve `getCanvas` canlı veri döndürdü. İçe alma, kesme, taşıma, kırpma ve kaydetme araçları listelendi. Yazma yolu sınanmadı. |
| Kadraj ve hareket | Konum, ölçek ve zaman tabanlı hareket | Transform ve keyframe yazma komutları listelendi. `getTransformKeyframes` geçerli, boş bir dizi döndürdü. Keyframe ekleme ve görsel interpolasyon sınanmadı. |
| Katmanlar, metin ve tipografi | Overlay, kesip çıkarma, yazı, font ve metin animasyonları | `addOverlay`, `addText`, `setTextFont`, `setTextAnimation`, maske ve katman araçları listelendi. Uygulama etkileri sınanmadı. |
| Renk, geçiş ve efekt | Geçiş, renk, filtre ve görsel efektler | `getCapabilities` geçiş, video efekti, filtre ve LUT kataloglarını sundu. `transitions` mevcut projede boş döndü. Uygulama etkileri sınanmadı. |
| Müzik | Uygulama içi müzik ve telifsiz olarak etiketlenen seçenekler | `searchMusic` sonuç döndürdü. `listMusicTracks` telifsiz sekmede 30 aday gösterdi. `addSongToComposition` ve `licensedMusicStatus` mevcut. Parça ekleme, dinleme, haklar ve export ses izi sınanmadı. |
| SFX, ritim ve miks | Ses efektleri ve kurgu sesi | `listSoundEffects` ve sunucuda `searchSoundEffects` sonuç verdi. Beat işaretleri, trim, volume, fade ve ducking araçları listelendi. Bunların sürekliliği ve ses çıktısı sınanmadı. |
| Storyboard | Meta storyboard özelliğini belgeliyor. | Denetlenen MCP aracında veya `appState` işlem listesinde özel storyboard eylemi görünmedi. Uygulama içi erişim ayrıca doğrulanmalı. Gerekirse senaryoyu ve görsel planı metin olarak geliştir, sahnelemeyi Edits timeline’ında kur. |
| Önizleme ve export | Uygulama içi önizleme ve filigransız dışa aktarma | `captureFrame` iki farklı zaman için görülebilir 270 × 480 kare döndürdü. Tam oynatma, sesli önizleme ve export sınanmadı. |

## Pratik kullanım

- Timeline saniyeleri ile kaynak veya klip saniyelerini karıştırma. Örneğin `setTransformKeyframes` klip başlangıcına göre yazarken `getTransformKeyframes` zaman çizelgesi zamanını okur. Koordinatları canlı şemadan teyit et. Bu sürümde merkez koordinatları 0–1 ve başlangıç noktası sol üsttür.
- Müziği `listMusicTracks` ile bul, mümkünse Edits içinde dinle ve parçayı tam `audioAssetId` ile ekle. Kütüphanedeki lisans etiketiyle hedef yayındaki yetkiyi ve export çıktısındaki sesi ayrı ayrı kontrol et. Lisanslı klip görünüyorsa `licensedMusicStatus` ile ses varlığı ve süre aralığını incele. Arama sonucu bir ses montajı değildir. Klipleri gerektiğinde ritim işaretleri, müzik geçişleri veya sessizlik üzerinden kur.
- Görüntü doğrulamasında `captureFrame` veya desteklenen video önizlemesini kullan. Export için canlı şemadan ayarları oku, işin tamamlanmasını bekle ve gerçek dosyayı kontrol et. `getCanvas` düzenleyici ölçülerini verir. Final piksel ölçülerini çıktı dosyasından ölç.

Resmî kaynaklar [Meta Edits duyurusu](https://about.fb.com/news/2025/04/introducing-edits-streamlined-video-creation-app/) ve [Meta’nın Türkiye App Store uygulama açıklaması](https://apps.apple.com/tr/app/edits-video-editor/id6738967378).
