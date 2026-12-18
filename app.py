"""Çoklu platform sosyal medya indirici.

Akış:
  1. /api/resolve       -> linki çözer, bulunan her medya için kısa ömürlü bir token üretir.
  2. /api/media/<token> -> medyayı sunucu üzerinden verir (?dl=1 ile indirme olarak).
  3. /api/zip           -> birden çok token'ı tek ZIP dosyasında verir.

Medya URL'leri istemciye hiç verilmez; böylece sunucu açık bir proxy'ye dönüşmez.
Ayrı ses/görüntü akışı ya da HLS kullanan medyalar (YouTube, Reddit, Instagram DASH…)
istendiğinde yt-dlp + ffmpeg ile sunucuda birleştirilip önbelleğe alınır.
"""

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from urllib.parse import quote, urlparse

import requests
from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory
from yt_dlp import YoutubeDL

try:
    import imageio_ffmpeg

    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FFMPEG = shutil.which("ffmpeg")

# venv'e kurulan deno (YouTube için JS çalışma ortamı) PATH'te bulunsun
os.environ["PATH"] = os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", "")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
COOKIES_FILE = os.path.join(BASE_DIR, "cookies.txt")  # isteğe bağlı (Netscape formatı)
CACHE_DIR = os.path.join(tempfile.gettempdir(), "saveit_cache")
TOKEN_TTL = 2 * 60 * 60  # saniye
MAX_ZIP_ITEMS = 200
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)

# anahtar: (görünen ad, alan adları). "pinterest.*" gibi girişler her uzantıyla eşleşir.
PLATFORMS = {
    "instagram": ("Instagram", ("instagram.com", "instagr.am")),
    "tiktok": ("TikTok", ("tiktok.com",)),
    "x": ("X / Twitter", ("twitter.com", "x.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com")),
    "youtube": ("YouTube", ("youtube.com", "youtu.be")),
    "facebook": ("Facebook", ("facebook.com", "fb.watch", "fb.com")),
    "reddit": ("Reddit", ("reddit.com", "redd.it")),
    "pinterest": ("Pinterest", ("pinterest.*", "pin.it")),
    "bluesky": ("Bluesky", ("bsky.app",)),
    "tumblr": ("Tumblr", ("tumblr.com",)),
    "snapchat": ("Snapchat", ("snapchat.com",)),
    "linkedin": ("LinkedIn", ("linkedin.com",)),
    "twitch": ("Twitch", ("twitch.tv",)),
    "kick": ("Kick", ("kick.com",)),
    "dailymotion": ("Dailymotion", ("dailymotion.com", "dai.ly")),
    "vk": ("VK", ("vk.com", "vkvideo.ru", "vk.ru")),
    "imgur": ("Imgur", ("imgur.com",)),
    "9gag": ("9GAG", ("9gag.com",)),
    "soundcloud": ("SoundCloud", ("soundcloud.com", "on.soundcloud.com")),
}

VIDEO_EXTS = {"mp4", "mov", "webm", "mkv", "m4v"}
AUDIO_EXTS = {"mp3", "m4a", "opus", "ogg", "wav", "aac", "flac"}
IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif", "heic", "avif"}
LABELS = {"video": "Video", "image": "Fotoğraf", "audio": "Ses"}

app = Flask(__name__, static_folder="static")

_tokens: dict[str, dict] = {}
_tokens_lock = threading.Lock()

shutil.rmtree(CACHE_DIR, ignore_errors=True)
os.makedirs(CACHE_DIR, exist_ok=True)


class ResolveError(Exception):
    pass


# --------------------------------------------------------------------------- tokens


def _register(source: dict, filename: str) -> str:
    """source: {"url", "headers"} (doğrudan akış) ya da {"page", "format", ...} (yt-dlp ile indir)."""
    now = time.time()
    token = secrets.token_urlsafe(16)
    with _tokens_lock:
        for key in [k for k, v in _tokens.items() if v["expires"] < now]:
            shutil.rmtree(os.path.join(CACHE_DIR, key), ignore_errors=True)
            del _tokens[key]
        if "url" in source:
            source["headers"] = {"User-Agent": UA, **(source.get("headers") or {})}
        _tokens[token] = {**source, "filename": filename, "expires": now + TOKEN_TTL, "lock": threading.Lock()}
    return token


def _get_token(token: str) -> dict | None:
    with _tokens_lock:
        entry = _tokens.get(token)
    if not entry or entry["expires"] < time.time():
        return None
    return entry


def _item(kind, source, thumb=None, thumb_headers=None, base="media", index=1, ext=None, label=None):
    ext = (ext or _guess_ext(source.get("url", ""), kind)).lower()
    filename = f"{base}_{index}.{ext}"
    if not thumb and kind == "image":
        thumb, thumb_headers = source["url"], source.get("headers")
    return {
        "type": kind,
        "label": label or LABELS[kind],
        "ext": ext,
        "filename": filename,
        "token": _register(source, filename),
        "thumb": _register({"url": thumb, "headers": thumb_headers}, f"thumb_{index}.jpg") if thumb else None,
    }


def _guess_ext(url: str, kind: str) -> str:
    m = re.search(r"\.([a-z0-9]{2,4})$", urlparse(url).path, re.I)
    if m and m.group(1).lower() in VIDEO_EXTS | AUDIO_EXTS | IMAGE_EXTS:
        return m.group(1)
    fmt = re.search(r"[?&]format=([a-z]+)", url)
    if fmt:
        return fmt.group(1)
    return {"video": "mp4", "audio": "mp3"}.get(kind, "jpg")


def _kind_for_ext(ext: str) -> str:
    return "video" if ext in VIDEO_EXTS else "audio" if ext in AUDIO_EXTS else "image"


def _safe(text: str, fallback: str) -> str:
    text = re.sub(r"[^\w\-]+", "_", text or "", flags=re.UNICODE).strip("_")
    return text[:60] or fallback


def _materialize(entry: dict) -> str:
    """yt-dlp kaynaklı medyayı (gerekirse ffmpeg ile birleştirerek) indirip yerel yolunu döndürür."""
    with entry["lock"]:
        if entry.get("path") and os.path.isfile(entry["path"]):
            return entry["path"]
        out_dir = tempfile.mkdtemp(dir=CACHE_DIR)
        opts = {
            **_ydl_opts(),
            "skip_download": False,
            "format": entry["format"],
            "outtmpl": os.path.join(out_dir, "media.%(ext)s"),
            "merge_output_format": "mp4",
            "noplaylist": entry.get("playlist_item") is None,
        }
        if entry.get("playlist_item") is not None:
            opts["playlist_items"] = str(entry["playlist_item"])
        with YoutubeDL(opts) as ydl:
            ydl.download([entry["page"]])
        files = [os.path.join(out_dir, f) for f in os.listdir(out_dir) if not f.endswith(".part")]
        if not files:
            raise ResolveError("Medya indirilemedi.")
        entry["path"] = max(files, key=os.path.getsize)
        return entry["path"]


# --------------------------------------------------------------------------- platforms


def detect_platform(url: str) -> str | None:
    host = (urlparse(url).hostname or "").lower()
    for name, (_, domains) in PLATFORMS.items():
        for d in domains:
            if d.endswith(".*"):
                if re.search(rf"(^|\.){re.escape(d[:-2])}\.[a-z.]+$", host):
                    return name
            elif host == d or host.endswith("." + d):
                return name
    return None


def resolve_x(url: str) -> dict:
    """X/Twitter: fxtwitter API'si oturum açmadan foto + video döndürür."""
    m = re.search(r"/status(?:es)?/(\d+)", url)
    if not m:
        raise ResolveError("Geçerli bir gönderi linki değil (…/status/123… bekleniyor).")
    tweet_id = m.group(1)
    try:
        r = requests.get(f"https://api.fxtwitter.com/status/{tweet_id}", headers={"User-Agent": UA}, timeout=15)
        data = r.json()
    except (requests.RequestException, ValueError):
        return resolve_ytdlp(url, "x")
    if data.get("code") == 404:
        raise ResolveError("Gönderi bulunamadı; silinmiş, gizli ya da link hatalı olabilir.")
    tweet = data.get("tweet") or {}
    media = (tweet.get("media") or {}).get("all") or []
    if not media:
        raise ResolveError("Bu gönderide indirilebilir medya bulunamadı (gizli hesap veya sadece metin olabilir).")

    author = (tweet.get("author") or {}).get("screen_name", "x")
    base = _safe(f"x_{author}_{tweet_id}", "x")
    items = []
    for i, med in enumerate(media, 1):
        if med.get("type") == "photo":
            src = med["url"]
            if "pbs.twimg.com" in src and "name=" not in src:
                src += ("&" if "?" in src else "?") + "name=orig"
            items.append(_item("image", {"url": src}, base=base, index=i))
        else:
            # En yüksek bit hızlı mp4 varyantını seç
            variants = [v for v in med.get("variants") or [] if "mp4" in (v.get("content_type") or v.get("url", ""))]
            best = max(variants, key=lambda v: v.get("bitrate") or 0, default=None)
            src = best["url"] if best else med["url"]
            label = "GIF (mp4)" if med.get("type") == "gif" else "Video"
            if med.get("height"):
                label += f" · {min(med['height'], med.get('width') or med['height'])}p"
            items.append(_item("video", {"url": src}, med.get("thumbnail_url"), base=base, index=i, ext="mp4", label=label))
    return {"title": (tweet.get("text") or "")[:140], "author": "@" + author, "items": items}


def _ydl_opts() -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "http_headers": {"User-Agent": UA},
    }
    if FFMPEG:
        # En iyi görüntü + ses (gerekirse birleştirilir); kısa kenarı 1080p ile sınırla, mp4'ü tercih et
        opts["format"] = "bv*+ba/b"
        opts["format_sort"] = ["res:1080", "vcodec:h264", "ext:mp4:m4a"]
        opts["ffmpeg_location"] = FFMPEG
    else:
        # ffmpeg yoksa ses+görüntüyü tek dosyada sunan en iyi format
        opts["format"] = "best[vcodec!=none][acodec!=none][ext=mp4]/best[vcodec!=none][acodec!=none]/best"
    if os.path.isfile(COOKIES_FILE):
        opts["cookiefile"] = COOKIES_FILE
    return opts


def _ydl_headers(ydl: YoutubeDL, info: dict, url: str) -> dict:
    headers = dict(info.get("http_headers") or {})
    try:
        cookie = ydl.cookiejar.get_cookie_header(url)
        if cookie:
            headers["Cookie"] = cookie
    except Exception:
        pass
    return headers


def resolve_ytdlp(url: str, platform: str) -> dict:
    with YoutubeDL({**_ydl_opts(), "noplaylist": True, "playlistend": 50}) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
        except Exception as exc:  # yt-dlp birçok farklı hata tipi fırlatır
            raise ResolveError(_clean_error(str(exc))) from exc

        is_playlist = bool(info.get("entries"))
        entries = [e for e in (info.get("entries") or [info]) if e][:50]
        names = ("channel", "uploader") if platform == "instagram" else ("uploader", "channel")
        author = next((info[k] for k in (*names, "uploader_id") if info.get(k)), platform)
        base = _safe(f"{platform}_{author}_{info.get('id', '')}", platform)
        items = []
        for i, entry in enumerate(entries, 1):
            vcodec, acodec = entry.get("vcodec"), entry.get("acodec")
            ext = (entry.get("ext") or "").lower()
            if vcodec not in (None, "none") or ext in VIDEO_EXTS:
                kind = "video"
            elif acodec not in (None, "none") or ext in AUDIO_EXTS:
                kind = "audio"
            else:
                kind = "image"

            protocol = entry.get("protocol") or ""
            if entry.get("requested_formats") or not protocol.startswith("http"):
                # Ayrı ses/görüntü ya da HLS/DASH: indirme anında sunucuda birleştir
                if not FFMPEG and entry.get("requested_formats"):
                    continue
                source = {
                    "page": entry.get("webpage_url") or url,
                    "format": entry.get("format_id") or "b",
                    "playlist_item": i if is_playlist and not entry.get("webpage_url") else None,
                }
                if kind == "video":
                    ext = "mp4"
            else:
                if not entry.get("url"):
                    continue
                source = {"url": entry["url"], "headers": _ydl_headers(ydl, entry, entry["url"])}

            label = LABELS[kind]
            w, h = entry.get("width"), entry.get("height")
            if kind == "video" and h:
                label += f" · {min(h, w or h)}p"
            thumb = entry.get("thumbnail") or info.get("thumbnail")
            items.append(_item(kind, source, thumb, None, base, i, ext or None, label))
    if not items:
        raise ResolveError("Medya bulunamadı.")
    return {"title": (info.get("description") or info.get("title") or "")[:140], "author": author, "items": items}


def resolve_gallerydl(url: str, platform: str) -> dict:
    """Fotoğraf / karusel / galeri / TikTok slayt gönderileri için gallery-dl."""
    cmd = [sys.executable, "-m", "gallery_dl", "-j", "--range", "1-50", url]
    if os.path.isfile(COOKIES_FILE):
        cmd[3:3] = ["--cookies", COOKIES_FILE]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=90)
        messages = json.loads(proc.stdout or "[]")
    except (subprocess.TimeoutExpired, ValueError) as exc:
        raise ResolveError("Gönderi okunamadı.") from exc

    urls = [m for m in messages if isinstance(m, list) and len(m) >= 3 and m[0] == 3]
    if not urls:
        err = next((m[1] for m in messages if isinstance(m, list) and m and m[0] == -1), None)
        detail = err.get("message") if isinstance(err, dict) else None
        raise ResolveError(_clean_error(detail or proc.stderr or "Medya bulunamadı."))

    meta = urls[0][2]
    author_obj = meta.get("author")
    if isinstance(author_obj, dict):
        author_obj = author_obj.get("uniqueId") or author_obj.get("name") or author_obj.get("handle")
    author = meta.get("username") or author_obj or meta.get("blog_name") or meta.get("subreddit") or platform
    post_id = meta.get("post_shortcode") or meta.get("shortcode") or meta.get("id") or ""
    base = _safe(f"{platform}_{author}_{post_id}", platform)
    parsed = urlparse(url)
    headers = {"Referer": f"{parsed.scheme}://{parsed.hostname}/"}
    items = []
    for i, (_, src, kw) in enumerate(urls, 1):
        if not src.startswith("http"):  # "ytdl:" vb. yönlendirmeler
            continue
        ext = (kw.get("extension") or _guess_ext(src, "image")).lower()
        if platform == "tiktok" and ext in AUDIO_EXTS:  # slaytlardaki arka plan müziği
            continue
        kind = _kind_for_ext(ext)
        thumb = kw.get("display_url") if kind == "video" else None
        items.append(_item(kind, {"url": src, "headers": headers}, thumb, headers, base, i, ext))
    if not items:
        raise ResolveError("Medya bulunamadı.")
    desc = meta.get("description") or meta.get("desc") or meta.get("title") or meta.get("text") or ""
    return {"title": str(desc)[:140], "author": str(author), "items": items}


def _clean_error(msg: str) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", msg or "")
    msg = re.sub(r"^(ERROR:\s*)?(\[[^\]]+\]\s*)?([\w-]+:\s*)?", "", msg.strip().splitlines()[-1] if msg.strip() else "")
    low = msg.lower()
    if "private" in low:
        return "Bu içerik gizli bir hesaba ait."
    if "login" in low or "cookies" in low or "rate-limit" in low or "401" in low or "sign in" in low:
        return ("Platform giriş istiyor ya da istek sınırına takıldı. Gizli hesaplar indirilemez; "
                "herkese açık içerikte hata sürerse README'deki cookies.txt adımını uygulayın.")
    if "unsupported url" in low or "no suitable" in low:
        return "Bu link desteklenmiyor."
    if "no video" in low or "no media" in low:
        return "Bu gönderide indirilebilir medya bulunamadı."
    return msg[:300] or "Bilinmeyen bir hata oluştu."


def resolve(url: str) -> dict:
    platform = detect_platform(url)
    if not platform:
        names = ", ".join(name for name, _ in PLATFORMS.values())
        raise ResolveError(f"Bu site desteklenmiyor. Desteklenenler: {names}.")
    if platform == "x":
        result = resolve_x(url)
    else:
        try:
            result = resolve_ytdlp(url, platform)
        except ResolveError as first:
            # Fotoğraf gönderileri / galeriler yt-dlp'de yoksa gallery-dl'i dene
            try:
                result = resolve_gallerydl(url, platform)
            except ResolveError:
                raise first
    result["platform"] = platform
    result["platform_name"] = PLATFORMS[platform][0]
    return result


# --------------------------------------------------------------------------- routes


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/platforms")
def api_platforms():
    return jsonify([{"id": k, "name": v[0]} for k, v in PLATFORMS.items()])


@app.post("/api/resolve")
def api_resolve():
    url = ((request.get_json(silent=True) or {}).get("url") or "").strip()
    if url and not re.match(r"^https?://", url):
        url = "https://" + url
    if not url:
        return jsonify(error="Lütfen bir link girin."), 400
    try:
        return jsonify(resolve(url))
    except ResolveError as exc:
        return jsonify(error=str(exc)), 422


def _content_disposition(name: str) -> str:
    ascii_name = name.encode("ascii", "ignore").decode() or "media"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


@app.get("/api/media/<token>")
def api_media(token):
    entry = _get_token(token)
    if not entry:
        abort(404)
    as_download = bool(request.args.get("dl"))

    if "page" in entry:
        try:
            path = _materialize(entry)
        except Exception:
            abort(502)
        return send_file(path, as_attachment=as_download, download_name=entry["filename"], conditional=True)

    headers = dict(entry["headers"])
    if request.headers.get("Range"):
        headers["Range"] = request.headers["Range"]
    try:
        upstream = requests.get(entry["url"], headers=headers, stream=True, timeout=30)
    except requests.RequestException:
        abort(502)
    if upstream.status_code >= 400:
        upstream.close()
        abort(502)

    out_headers = {"Cache-Control": "private, max-age=600", "Accept-Ranges": "bytes"}
    for h in ("Content-Type", "Content-Length", "Content-Range"):
        if h in upstream.headers:
            out_headers[h] = upstream.headers[h]
    if as_download:
        out_headers["Content-Disposition"] = _content_disposition(entry["filename"])

    def generate():
        try:
            yield from upstream.iter_content(chunk_size=64 * 1024)
        finally:
            upstream.close()

    return Response(generate(), status=upstream.status_code, headers=out_headers)


@app.post("/api/zip")
def api_zip():
    tokens = (request.get_json(silent=True) or {}).get("tokens") or []
    if not isinstance(tokens, list) or not tokens:
        return jsonify(error="İndirilecek medya seçilmedi."), 400
    tokens = [t for t in tokens if isinstance(t, str)][:MAX_ZIP_ITEMS]

    fd, zip_path = tempfile.mkstemp(suffix=".zip", dir=CACHE_DIR)
    os.close(fd)
    used, errors, added = set(), [], 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
        for token in tokens:
            entry = _get_token(token)
            if not entry:
                errors.append("Bir medyanın süresi dolmuş; linki yeniden ekleyin")
                continue
            name, n = entry["filename"], 1
            while name in used:
                stem, dot, ext = entry["filename"].rpartition(".")
                n += 1
                name = f"{stem}({n}).{ext}" if dot else f"{entry['filename']}({n})"
            try:
                if "page" in entry:
                    zf.write(_materialize(entry), name)
                else:
                    with requests.get(entry["url"], headers=entry["headers"], stream=True, timeout=30) as r:
                        r.raise_for_status()
                        with zf.open(name, "w", force_zip64=True) as out:
                            for chunk in r.iter_content(chunk_size=256 * 1024):
                                out.write(chunk)
                used.add(name)
                added += 1
            except Exception as exc:
                errors.append(f"{entry['filename']}: {type(exc).__name__}")
        if errors:
            zf.writestr("HATALAR.txt", "İndirilemeyen dosyalar:\n" + "\n".join(errors))

    if not added:
        os.remove(zip_path)
        return jsonify(error="Hiçbir dosya indirilemedi. Linklerin süresi dolmuş olabilir."), 502

    resp = send_file(zip_path, as_attachment=True, download_name=f"saveit_{datetime.now():%Y%m%d_%H%M%S}.zip")
    resp.headers["X-Failed-Count"] = str(len(errors))

    def cleanup():
        try:
            os.remove(zip_path)
        except OSError:
            pass

    resp.call_on_close(cleanup)
    return resp


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    host = os.environ.get("HOST", "0.0.0.0")  # telefondan erişim için ağa açık
    app.run(host=host, port=port, debug=False, threaded=True)
