# Kamera, koordinat ve tipografi

Zamanın sahibi sahne planıdır. `VIDEO.fps` değerini doğrula. 30 FPS’te 2,4 s = 72 kare, 18 kare = 0,6 s; sahne mutlak f60’da başlarsa içindeki f18 kompozisyonda f78’dir. `Sequence` içindeki `useCurrentFrame()` yereldir. Bir hedef hareketinde başlangıç, hedefe yerleşme ve sabit okuma payını ayrı hesapla. Mevcut `getTargetHoldStartFrame` yaklaşık sahnenin ilk %30’unda, en geç f18’de hedef ölçeğine yerleşir. Normal intro `MasterIntroScene` kendi cover kamera ayarlarını, overview ve outro contain yerleşimini kullanır. Hedef `detailId` ile detail/observation’a bağlanır; intro için doğrulanmış focal koordinat ve ölçeği açıkça girip ilk kareyi kontrol et. Bir detail sahnesi ardından aynı hedefte observation varsa ilk sahne metni devreder; ikinci yaklaşma yerine ortak trajektori veya hold kullan.

| Görsel ihtiyaç | Karar |
| --- | --- |
| Küçük yüz/el veya kenar hedefi | Öğeyi ilk sabit karede tanınır yap. Kısa hareket veya kesme ve ardından okuma payı. Başlık hedefi örtüyorsa üst/alt safe zone’u değiştir. |
| Uzun yatay mimari çizgi, panorama | Önce contain ile ilişkinin uçlarını göster. Pan ancak çizginin izlenmesini kolaylaştırıyorsa. İki kanıt dikey kadraja sığmıyorsa geniş görüş ve iki kontrollü kesme. |
| Dikey portre veya uzun eser adı | Oranı koru. Göze alan bırak. Başlığı iki veya üç satıra sararak ölç, kısa editoryal başlığı künyeden ayır. |
| Düşük çözünürlük | Orijinalden güvenli ölçek bırak veya closer yerine overview’ı kullan. Asset’i büyütüp yeni detay varmış gibi sunma. |

`camera.tsx::resolveArtworkFraming` açık cover geometrisini, `targetRequiresContain` ve `getSafeTargetScale` bölge ve boşluğu, `resolveContainTransform` güvenli contain hareketini yönetir. `scenes.tsx::observationTextStyle` hedef çok aşağıdaysa metni yukarı alır. `text.tsx::getSafeEditorialFontSize` satır sınırına göre yazıyı ayarlar. Yazıyı resim transform’undan ayrı tut. 1080×1920 ve telefon boyutunda kontrol et. Parlak zemin için yazının konumunu veya okunurluğu sağlayan ölçülü gölge/zemini değiştir.

## Dönüşüm ve çalışan deneme

Aynı görsel uzayında `[left, top, right, bottom] = [0.20, 0.30, 0.50, 0.70]` → `{x: 0.20, y: 0.30, width: 0.30, height: 0.40}`. Bu işlem kutu biçimini dönüştürür. Ayrı uzaylar için önce orijinal piksel koordinatını geri bul:

- Orijinal W×H. Önceden kırpılan alanın ofseti (cx, cy) ve boyutu (cw, ch) ise kırpılmış görseldeki normalize nokta (u, v) → kaynak pikselleri (cx + u×cw, cy + v×ch). Formülü iki köşeye uygula, sonra W ve H’ye böl.
- Çerçeveli tasarımda ofseti görselin gerçek yerleşiminden ölç. Contain için `s = min(w/W, h/H)`, cover için `s = max(w/W, h/H)`. Render ofseti `(ox, oy)` ise kaynak piksel → ekran `(ox + s×x, oy + s×y)`. Odağa göre pan/crop ofsetini ve padding’i ekle. Ters dönüşümde ofseti çıkar, ölçeğe böl. Letterbox’a düşen noktayı reddet. Taranmış çerçeve kırpıldıysa önce bu ofseti de geri al.
- Sentetik örnek: W=2400 H=1200. Kaydedilmiş cover crop’u `[1800, 240, 2400, 960]` piksel. Cover içindeki işaretçinin kutusu `[0.60, 1/3, 0.80, 8/15]` → orijinalde `[2160, 480, 2280, 624]` → `{x:0.90,y:0.40,width:0.05,height:0.12}`, merkez `(0.925,0.46)`. İki `ReelData` kopyasında aynı f78’i render et. Biri crop uzayını doğrudan kullanarak gri duvara, diğeri doğru dönüşümle kırmızı işarete gider. Hedefin sınırlarını çıktıda ve debug overlay’de doğrula. Sayısal kutuyu ekranda doğru yere oturmadan kabul etme.

## Hata örnekleri

Belirti → olası neden → kontrol → küçük düzeltme → kanıt:

- El yerine arka plan → crop uzayı, yanlış transform origin veya çift ölçek → `targetRegion`, orijinal ölçü, `resolveArtworkFraming` → tek dönüşüm ve kaynak koordinatı → aynı f78’de işaret ve bölge içeride.
- Kesmede sıçrama → 30 FPS dönüşümü veya iki sahnede zıt ölçek/merkez → `createScenePlan`, önceki son kare ve sonraki ilk kare → komşu endpoint’leri hizala ya da kesmeyi anlamlı değişime taşı → iki sınır karesi ve kısa klip.
- Yazı resimle büyüyor veya kayboluyor → ortak transform ya da açık bölge → `scenes.tsx`, iki ölçeğin telefon örneği → bağımsız yazı katmanı ve kontrast → aynı puntoda okunur iki kare.
- Tek hedefe arka arkaya zoom → detail ve observation ayrı hareket açıyor → `shouldRenderDetailObservation`, scene cameras → biri yerleşir, diğeri hold → kesme çevresi boyunca aynı odak.
- Studio ve final ayrışıyor → farklı props/asset/Chrome/font/sıcak önbellek → aynı commit, props, gerçek frame ve tarayıcı ile karşılaştır → font ve asset’i yerelde sabitle, gerekiyorsa font yüklenmesini beklet → aynı frame’de karşılaştırma. `Date.now()`, `Math.random()` veya render anında ağ isteğiyle görünümü değiştirme; frame, props, sabit seed ve önceden yerelleştirilmiş asset kullan.

Zaman ve renderer API’lerini kurulu `4.0.x` sürümü üzerinden kontrol et. [useCurrentFrame](https://www.remotion.dev/docs/use-current-frame) · [renderMedia](https://www.remotion.dev/docs/renderer/render-media).
