<div align="center">

<img src="docs/simge.png" width="96" alt="">

# Bilge Kağan

**Bilgisayarınızda çalışan Türkçe asistan. Belgelerinizde ve web'de arar, kaynağını gösterir.**

Windows 10/11 · MIT lisansı · Telemetri yok

</div>

![Sohbet ekranı: cevabın kaynağı yan panelde açık](docs/sohbet.png)

## Ne yapar?

- **Belgelerinizden cevaplar.** PDF, Word, PowerPoint, Excel, EPUB, HTML, Markdown ve metin dosyalarınızı klasöre atın, sorunuzu sorun. Kaynağa tıklayınca ilgili bölüm yanda açılır; PDF'lerde sayfanın kendisi, dayanılan cümle işaretli olarak görünür.
- **Taranmış PDF'leri de okur.** Görüntüden oluşan sayfaların metni arka planda, bilgisayarınızda tanınır.
- **İstediğiniz belgeyle sınırlanır.** **Belge seç** ile sohbeti bir ya da birkaç belgeyle sınırlayın; cevap yalnızca onlardan gelir. Sık kullandığınız seçimleri koleksiyon olarak kaydedin. Dosyayı doğrudan sohbete de bırakabilirsiniz: kütüphaneye eklenir ve sohbet onunla sınırlanır.
- **Belgelerin içinde arar.** Kütüphane sayfasından bütün belgelerinizin metninde arayın; bunun için modeli yüklemeniz gerekmez.
- **Uzun belgeleri özetler.** **Özetle** seçili belgeyi baştan sona, gerekirse bölüm bölüm okur ve maddelerin yanına dayandığı yeri yazar.
- **Güncel konularda web'e bakar.** Hava durumu ya da son sürüm gibi sorularda aramayı kendisi başlatır. Ne aradığını ve hangi sayfayı okuduğunu sohbette görürsünüz; isterseniz web'i tamamen kapatırsınız.
- **Düz sohbet.** İsterseniz modelle araçsız konuşursunuz: kütüphane, web ve sistem mesajı olmadan, modelin kendi ayarlarıyla.
- **Kendi sunucunuza bağlanır.** Modeller sayfasındaki **Dış sunucu** bölümüne adresi (ör. `127.0.0.1:8080`) ve gerekiyorsa API anahtarını yazın; Polystrata, Unsloth Studio, llama-server ya da LM Studio gibi OpenAI uyumlu bir sunucudaki modelle sohbet edin.
- **Kartlarla çalıştırır.** **Kart hazırla** belgeden kaynaklı soru-cevap kartları çıkarır; bildiğiniz kartlar giderek seyrek sorulur. Kartları elle ya da sohbetteki bir cevaptan da ekleyebilir, desteleri Anki'ye aktarabilir, Anki ya da CSV dosyasından kart alabilirsiniz.
- **Sohbetler elinizin altında.** Sohbetlerde arayın, önemlileri üstte tutun, adlarını değiştirin, son sorunuzu düzeltin, istediğiniz cevaptan ayrılıp kopyasında sürdürün, Markdown olarak dışa aktarın, yazdırın ya da PDF olarak kaydedin. Ayarlar > Cevap üretimi'ndeki **Kişisel talimat** her cevapta dikkate alınır; sık yazdıklarınızı **Hazır istemler**'e kaydedebilirsiniz. Kısayollar: Ctrl+N yeni sohbet, Ctrl+K arama, Esc durdurma.
- **Sesli okur, yedek alır.** **Sesli oku** cevabı Windows'un Türkçe sesiyle okur. Ayarlar > Uygulama'dan sohbetlerinizi ve kartlarınızı tek dosyaya yedekleyebilir, açık ya da koyu görünümü ve yazı boyutunu seçebilirsiniz.
- **Yerelde çalışır.** Model, belgeler ve sohbetler bilgisayarınızda kalır. Hesap ya da API anahtarı gerekmez.
- **Ayar istemez.** Donanımınızı tanır; uygun modeli, bağlam boyutunu ve llama.cpp sürümünü seçer. Her ayarı sonradan elle değiştirebilirsiniz.
- **Kendini günceller.** Uygulama, modeller ve llama.cpp uygulamanın içinden yenilenir.

## Kurulum

1. [Son sürüm sayfasından](https://github.com/salihyesil59/bilge-kagan-app/releases/latest) `BilgeKagan-Setup-….exe` dosyasını indirip çalıştırın. Yönetici izni gerekmez.
2. Uygulama açılınca **Kur ve başla** düğmesine basın. Gerekli modeller ve llama.cpp bir kez indirilir (ekran kartınıza göre yaklaşık 5-11 GB). Modeller Hugging Face klasörünüzde varsa uygulama onları kendisi bulur; başka bir yerdeyse **Bilgisayardan seç** ile gösterebilirsiniz. Dosyalar kopyalanmaz, bulundukları yerden kullanılır.
3. Kütüphane sayfasından belgelerinizi ekleyin ve sorun.

Sonraki açılışlarda model kendiliğinden yüklenmez: sol alttaki **Yükle** ile belleğe alır, **Çıkar** ile belleği boşaltırsınız.

Kurulum dosyası imzalı olmadığı için Windows "tanınmayan uygulama" uyarısı gösterebilir.

> [!TIP]
> **"llama.cpp dosyaları eksik" uyarısı görürseniz:** Antivirüs yazılımları, yeni yayımlanan bir llama.cpp sürümünü henüz tanımadığı için `llama-server.exe` dosyasını silebilir. Bu her sürümde olmaz; örneğin b13435 sürümünde Kaspersky ile görüldü. Uygulama dosyaları llama.cpp'nin resmî GitHub sayfasından indirir ve SHA-256 özetlerini doğrular.
>
> Önce antivirüsünüzün raporuna bakın. Dosyaya güveniyorsanız Ayarlar > llama.cpp bölümünde yolu yazan klasöre izin verin, sonra **Onar**'a basın. İzin vermek istemezseniz birkaç gün sonra yeniden deneyebilirsiniz.

## Hangi bilgisayarda çalışır?

Uygulama seçimi kendisi yapar; tablo fikir vermek içindir.

| Ekran kartı belleği | Sohbet modeli | Bağlam |
|---|---|---|
| 16 GB ve üstü | Q8_0 (9,6 GB) | 40K |
| 12 GB | Q4_K_M (5,5 GB) | 32K |
| 8 GB | IQ4_XS (5,0 GB) | 24K |
| 6 GB | IQ3_XXS (3,7 GB) | 16K |

Ekran kartı yetmezse model işlemcide çalışır, ama belirgin biçimde yavaşlar. NVIDIA'da CUDA, AMD ve Intel'de Vulkan kullanılır; ROCm ve yalnız işlemci seçenekleri Ayarlar'dadır.

Şimdiye kadar tek bir bilgisayarda (RTX 4060, 8 GB) CUDA, Vulkan ve yalnız işlemciyle denendi; CUDA'da saniyede yaklaşık 43 token yazıyor. AMD ve Intel kartlarda henüz denenmedi; diğer donanımlardan gelecek [geri bildirimler](https://github.com/salihyesil59/bilge-kagan-app/issues) çok işe yarar.

![Modeller sayfası](docs/modeller.png)

## Modeller

| | Görevi |
|---|---|
| [Kagan-Bilge-9B](https://huggingface.co/salihyesil59/Kagan-Bilge-9B-GGUF) | Sohbet, araç kullanımı |
| [Kagan-Bilge-embedding-1B](https://huggingface.co/salihyesil59/Kagan-Bilge-embedding-1B-GGUF) | Belgelerde anlamca arama |

Bilgisayarınızdaki başka GGUF modellerini de ekleyebilirsiniz. Belge ve web araması [local-library](https://github.com/salihyesil59/local-library), modellerin çalıştırılması [llama.cpp](https://github.com/ggml-org/llama.cpp) ile yapılır.

## Bilmeniz gerekenler

- 9 milyar parametreli bir model yanılabilir: yanlış ayrıntı ekleyebilir, kaynak numarasını yazmayı unutabilir. Önemli bilgileri kaynaktan doğrulayın.
- Web araması açıkken arama sorgusu arama motoruna, açılan sayfanın adresi de o siteye gider. Belgeleriniz yüklenmez; ancak model sorguyu yazarken sohbette geçen ifadeleri kullanabilir. Bunu istemiyorsanız Web'i **Kapalı** yapın.
- Uzun belgenin özeti bölümlerden çıkarılan notlarla yazılır; ayrıntılar atlanabilir. Yanındaki kaynak numaralarını uygulama kelime benzerliğiyle bulur.
- Kartları model yazar; soru ya da cevap yanlış olabilir. Kaynağına bakıp kartı düzeltebilirsiniz.
- Taranmış PDF'leri Windows'un kendi metin tanıması (OCR) okur; Türkçe dil paketi yoksa Türkçe harfler yanlış tanınabilir. El yazısı ve silik sayfalarda hata çoğalır.

## Kaynaktan çalıştırma

[Git](https://git-scm.com) ve [uv](https://docs.astral.sh/uv/) gerekir:

```powershell
git clone https://github.com/salihyesil59/bilge-kagan-app
cd bilge-kagan-app
uv venv --python 3.13
uv pip install -e ".[dev]"
.venv\Scripts\python -m bilge_kagan.app
```

Testler için `.venv\Scripts\python -m pytest`, kurulum dosyası için `packaging\build.ps1` ([Inno Setup 6](https://jrsoftware.org/isinfo.php) gerekir).

## Lisans

Uygulamanın kodu [MIT](LICENSE) lisanslıdır. Modeller ayrı olarak Bilge Community License 1.0 kapsamındadır:

Built with Bilge — https://bilge.gov.tr/license

Bu bağımsız bir projedir; TÜBİTAK BİLGEM'in resmî ürünü değildir.
