# Yerel render, ses ve QC

## Normal üretim ve yerel final

Bu checkout’ta `src/planner/integration.ts::runReelIntegration` QC’den sonra AFM zenginleştirmesi yapar. `--render` için `hasUsableAfmMusic` zorunludur. `src/planner/batch.ts` de AFM uygular ve yoksa render yolunu kapatır. `scripts/render-reel.ts::renderReelVideo` AFM kimliği ve deep medya kontrolde etkin ses ister. `src/release/package.ts` paketlerken ve doğrularken AFM kimliğini denetler. `src/media/render-verification.ts` `requireAudio:true` olduğunda ses yokluğunu ve -90 dB ve altını reddeder. Ayrıca mevcut fresh planner şemasında `musicProfile` zorunlu. Skill planı yalnızca görsel olarak hazırla. Bu kapılar varken müzik entegrasyonu kurmak, kimlik eklemek veya sentetik sessizlik üretmek yol değildir.

Yalıtılmış kopyada `npm run plan -- data/handoffs/starry-night.json --mock` mevcut fixture’ı derler. Görsel çalışma ağacında eksik, ancak `HEAD` içinde varsa `git show HEAD:public/artworks/starry-night.jpg` ile yalnızca kopyaya çıkar. `tsx` CLI IPC kısıtına takılırsa yerel Node ile `node --import tsx scripts/plan.ts …` eşdeğerdir. Gerçek eserde doğrulanmış kaynak verisiyle ayrı `ReelData` kopyası hazırla. Mevcut sahne türlerine sadık kal, `validateRenderableReelData` ile kontrol et, local asset’leri geçici `public` ağacına yerleştir. Kaynak ve hak bilgisi eksikse yayın için doğrulanmış gibi gösterme.

Mevcut Remotion kompozisyonunu yerel olarak kullan. Repo QC için `data/reels/<id>.json` gerekir; kök props nesnesi `ArtfolioV2-PlannedReel` için doğrudan `ReelData` olmalıdır. Örneğin izole checkout’tan:

```sh
npm run qc -- <id> --debug-targets
./node_modules/.bin/remotion render src/index.ts ArtfolioV2-PlannedReel output/local-reel.mp4 \
  --props=data/reels/<id>.json --codec=h264 --muted --overwrite=false
ffprobe -v error -show_entries stream=codec_type,codec_name,width,height,r_frame_rate:format=duration \
  -of json output/local-reel.mp4
ffmpeg -v error -xerror -i output/local-reel.mp4 -f null -
```

Finalde debug overlay’i kapat. Bu yerel final, normal yayın release’inin ayrı kanıtından yoksundur. Kapak talep edildiyse bağımsız dosyayı birlikte teslim et. Render süresi sahne frame toplamı / FPS olmalı. Ses beklenmiyorsa `ffprobe` çıktısında ses akışı olmamalı. Yerel renderer varsayılanıyla ses kaynakları olmasa da sessiz AAC oluşabilir. `--muted` kullan. Elindeki müziksiz, anlatıcısız kopyada istenmeyen sessiz audio akışı kalırsa yeni hedefe `ffmpeg -i input.mp4 -map 0:v:0 -c:v copy -movflags +faststart -n output.mp4` ile video stream’ini taşı ve yeniden prob et. Anlatıcı isteniyorsa bu komutu kullanma. [Remotion render CLI](https://www.remotion.dev/docs/cli/render).

## Anlatıcı ve altyazı

`ReelData.voiceover {src, volume}` `AudioSystem` ile kompozisyon başlangıcından oynar. Dalda normal planlayıcının ses üretip bağladığını varsayma. Yerel, konuşma dışında ses taşımayan varlığı kullan. `--muted` bayrağını bu işte kullanma. Ses başta başlamayacaksa gerçek dosyayı yerelde uygun ofsetle hazırla veya istenmiş bir özellik çalışmasında başlangıç alanını uçtan uca bağla. ffprobe ile kaynak süreyi ölç, konuşmanın başı ve sonu için gerçek MP4 parçasını dinle. Süre 2,67 s ise 30 FPS’te ilk yaklaşık 81 kareyi kaplar; son kelimeye ve okuma süresine pay bırak.

`ReelData.captions[]` (text/startMs/endMs/confidence) şemada kayıtlı ama mevcut `ReelComposition` timed caption çizmez. Ekran yazısı sahne/detay metnidir. Gönderi açıklaması `src/social/social-copy.ts` çıktısıdır. Altyazı istenirse gerçek konuşmaya göre ayrı SRT/VTT teslim et veya istenen görünür altyazıyı yerel export adımında açıkça yak ve tekrar QC yap. “Altyazı var” demeden geçişin iki tarafında görünür çıktıyı doğrula. Anlatıcı-only finalde audio akışı, kaynak tekliği ve klipte anlaşılabilirlik gerekir. Ses seviyesi tek başına içeriği veya senkronu kanıtlamaz.

## Kanıt seç

M2/16 GB için önce kapanışı dahil birkaç still, sonra gerektikçe seçili aralıkta kısa klip, sonra final. Yerel varsayılan renderer concurrency vermiyor; paralelliği ölçülen RAM/render süresine göre ayarla, Chrome/ffmpeg süreçleri birikiyorsa paralelliği azalt. Managed macOS sandbox, tsx IPC (`EPERM`) veya Chrome başlangıcını (`MachPortRendezvousServer / SIGTRAP`) engelleyebilir. Aynı yerel komutu yalnızca çalışma kopyasında ve gerekiyorsa dar kapsamlı çalışma izniyle yeniden dene. QC contact sheet ve summary varsa yeniden kullan. f0, hedefe yerleşme, en yoğun yazı, kritik kesmenin iki yanı ve kapanışı telefon boyutunda incele. Hareket ve ses eşlemesini kısa kliple kontrol et. Hatasız decode, 1080×1920, 30 FPS, H.264, süre ve audio beklentisini ölç. Paket istendiyse manifest/hash ve gerekli dosyaları da kontrol et.

- Yapı ve sözleşme: `tests/planner.test.ts`, `tests/scene-plan-validation.test.ts`, `tests/detail-observation-sync.test.ts`, `tests/planned-reel-captions.test.ts`. Bazı testler salt yerel, Git dışı cache/props verilerine bağlı.
- Gerçek kare: `npm run test:visual` dört golden PNG’yi byte düzeyinde karşılaştırır. `scripts/qc.ts` gerçek checkpoint kareleri üretir; birkaç still hareketin doğrulaması değildir.
- Final medya: `src/media/render-verification.ts::verifyRenderMedia`, `tests/render-session*.test.ts`, `tests/release-package.test.ts`; test çiftleriyle geçen bir testten gerçek MP4 kanıtı çıkarma. Gerçek dosyayı ffprobe ve tam decode ile doğrula.

Bir render komutu başarısızsa mevcut kanıtı koru; eksik dosyayı, fontu, Chrome’u veya gate’i belirle. Bilinen nedeni düzeltmeden aynı finali tekrar tekrar çalıştırma. Başka bağımsız kabul adımları varsa ilerle.
