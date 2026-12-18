# SaveIt — çoklu platform medya indirici

Linkleri tek tek ya da toplu ekle → videoları, Reels'leri, fotoğrafları ve sesleri seç → tek ZIP olarak (ya da tek tek) indir.

## Desteklenen siteler

| Platform | İçerik | Not |
|---|---|---|
| Instagram | Reels, video, fotoğraf, karusel | Sık sık giriş istiyor → `cookies.txt` |
| TikTok | Video, fotoğraf slaytları | |
| X / Twitter | Video, GIF, fotoğraf | Girişsiz (fxtwitter API) |
| YouTube | Video, Shorts (en fazla 1080p) | Ses + görüntü ffmpeg ile birleştirilir |
| Facebook | Herkese açık video / Reels | |
| Reddit | Video, galeri | Reddit girişsiz istekleri engelliyor → `cookies.txt` gerekli |
| Pinterest | Video, görsel pinler | |
| Bluesky | Fotoğraf, video | |
| Tumblr | Fotoğraf, video | |
| Snapchat | Spotlight, herkese açık hikâyeler | |
| LinkedIn | Herkese açık videolar | |
| Twitch / Kick | Klipler, VOD'lar | |
| Dailymotion, VK, Imgur, 9GAG | Video / görsel | |
| SoundCloud | Ses | |

Threads desteklenmiyor (indirme kütüphanelerinde desteği yok). Vimeo artık giriş istediği için listeden çıkarıldı.

## Kurulum

```bash
python -m venv .venv
```

```bash
.venv/Scripts/python -m pip install -r requirements.txt
```

```bash
.venv/Scripts/python app.py
```

Sonra tarayıcıda http://127.0.0.1:5000 adresini aç. Portu `PORT` ortam değişkeniyle değiştirebilirsin. Windows'ta `baslat.bat` her şeyi (sanal ortam, kurulum, tarayıcı) kendisi yapar.

Sunucu varsayılan olarak ağa açık dinler (`0.0.0.0`), böylece aynı Wi-Fi'deki telefondan `http://<bilgisayarın-IP'si>:5000` ile açılabilir. Uygulamada şifre yoktur; ortak ağlarda yalnızca bu bilgisayardan erişim için `HOST=127.0.0.1` ver.
Ayrıca bir şey kurman gerekmez: ffmpeg (`imageio-ffmpeg`) ve YouTube'un istediği JS çalışma ortamı (`deno`) pip ile geliyor.

## Kullanım

1. Bir ya da birden fazla linki kutuya yapıştır (her satıra bir link) ve **Ekle**'ye bas. Linkler kuyruğa eklenir ve arka planda çözülür.
2. Her gönderideki medyalar küçük resim olarak listelenir. Tıklayarak seçimi aç/kapat; ↓ ile tek bir dosyayı indir.
3. Alttaki çubuktan **ZIP olarak indir** (seçilenlerin hepsi tek dosyada) ya da **Tek tek indir**.

Link listesi tarayıcıda saklanır; sayfayı yenileyince linkler yeniden çözülür.

## "Giriş istiyor" hatası (Instagram, Reddit…)

1. Tarayıcıda ilgili siteye giriş yap.
2. "Get cookies.txt LOCALLY" gibi bir eklentiyle çerezleri **Netscape formatında** dışa aktar
   (birden fazla sitenin çerezlerini aynı dosyada birleştirebilirsin).
3. Dosyayı proje klasörüne `cookies.txt` adıyla koy ve sunucuyu yeniden başlat.

`cookies.txt` hesaplarına erişim sağlar; kimseyle paylaşma, git'e ekleme.

## Nasıl çalışır

- `POST /api/resolve` linki çözer ve her medya için 2 saatlik bir token üretir.
- `GET /api/media/<token>` medyayı sunucu üzerinden verir (`?dl=1` → indirme).
- `POST /api/zip` (`{"tokens": [...]}`) seçilenleri tek ZIP'te verir; indirilemeyenler `HATALAR.txt` içinde listelenir.
- Ayrı ses/görüntü ya da HLS akışı kullanan medyalar ilk istendiğinde sunucuda indirilip birleştirilir ve önbelleğe alınır.
- Ham CDN adresleri istemciye verilmez ve yalnızca listedeki siteler kabul edilir, böylece sunucu açık proxy olarak kötüye kullanılamaz.

Platformlar arayüzlerini sık değiştirir; bir şey bozulursa önce şunu dene:

```bash
.venv/Scripts/python -m pip install -U "yt-dlp[default,curl-cffi]" gallery-dl
```

Yalnızca herkese açık içerikleri, kendi içeriğini ya da indirme iznin olan medyayı indir;
platformların kullanım koşullarına ve telif haklarına uy.
