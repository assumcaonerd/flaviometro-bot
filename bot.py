import os, re, glob, json, shutil, subprocess, time, uuid, logging, html as htmlmod
import requests
import telebot
from telebot.types import InputMediaPhoto, InputMediaVideo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
# Segredos são fornecidos apenas pelo ambiente da hospedagem.
bot = telebot.TeleBot(os.environ["TELEGRAM_BOT_TOKEN"])
BASE = os.environ.get("DATA_DIR", "/tmp/flaviobot")
os.makedirs(BASE, exist_ok=True)
YTDLP = shutil.which("yt-dlp") or "yt-dlp"
GALLERYDL = shutil.which("gallery-dl") or "gallery-dl"
OUT = os.path.join(BASE, "downloads")
COOKIES = os.path.join(BASE, "cookies")
os.makedirs(OUT, exist_ok=True)
os.makedirs(COOKIES, exist_ok=True)
# Copia a configuração inicial sem sobrescrever ajustes persistentes.
for name in ("allowed.json", "open_chats.json", "channel.json"):
    dst = os.path.join(BASE, name)
    if not os.path.exists(dst):
        shutil.copyfile(os.path.join(os.path.dirname(__file__), name), dst)

LIMIT = 49 * 1024 * 1024
PHOTO_LIMIT = 10 * 1024 * 1024
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".avif")

SITES = {
    "instagram": ("Instagram", r"(?:^|\.)(instagram\.com|instagr\.am)$"),
    "x":         ("X (Twitter)", r"(?:^|\.)(x\.com|twitter\.com|fxtwitter\.com|vxtwitter\.com|fixupx\.com)$"),
    "youtube":   ("YouTube", r"(?:^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com)$"),
    "pinterest": ("Pinterest", r"(?:^|\.)(pinterest\.[a-z.]+|pin\.it)$"),
    "tiktok":    ("TikTok", r"(?:^|\.)(tiktok\.com)$"),
    "kwai":      ("Kwai", r"(?:^|\.)(kwai\.com|kw\.ai|kwai\.net|kwai-video\.com|kuaishou\.com)$"),
    "facebook":  ("Facebook", r"(?:^|\.)(facebook\.com|fb\.watch|fb\.com)$"),
}
SHORT_HOSTS = ("fb.watch", "pin.it", "kw.ai", "k.kwai.com", "s.kwai.app", "v.kuaishou.com")
URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)

ACL = os.path.join(BASE, "allowed.json")

def load_acl():
    try: return json.load(open(ACL))
    except Exception: return {"owner": None, "allowed": []}

OPEN = os.path.join(BASE, "open_chats.json")

def load_open():
    try: return set(json.load(open(OPEN)))
    except Exception: return set()

def register_channel(chat):
    ids = load_open(); new = {chat.id}
    try:
        linked = getattr(bot.get_chat(chat.id), "linked_chat_id", None)
        if linked: new.add(linked)
    except Exception as e: logging.warning(f"get_chat falhou: {e}")
    if not new <= ids:
        json.dump(sorted(ids | new), open(OPEN, "w"))
        logging.info(f"canal aberto registrado: {chat.id} ({getattr(chat, 'title', '')}) + {new - {chat.id}}")

def is_public(m):
    return m.chat.type == "channel" or (m.chat.type in ("group", "supergroup") and m.chat.id in load_open())

CHAN = os.path.join(BASE, "channel.json")
PENDING = {}

def load_chan():
    try: return json.load(open(CHAN))
    except Exception: return {}

def save_chan(c): json.dump(c, open(CHAN, "w"), indent=2, ensure_ascii=False)

def set_channel(chat, invite=None):
    c = load_chan()
    if c.get("id") and c["id"] != chat.id and not invite: return
    c.update(id=chat.id, title=getattr(chat, "title", "") or c.get("title", ""))
    if invite: c["invite"] = invite
    elif getattr(chat, "username", None): c["invite"] = f"https://t.me/{chat.username}"
    elif not c.get("invite"):
        try: c["invite"] = bot.export_chat_invite_link(chat.id)
        except Exception as e: logging.warning(f"sem link de convite: {e}")
    save_chan(c); logging.info(f"canal obrigatório: {c}")

class MembershipUnavailable(Exception):
    pass

MEMBERSHIP_ERROR = "Não consegui consultar sua inscrição no Telegram agora. Tente novamente em instantes."

def in_channel(uid):
    c = load_chan()
    if not c.get("id"): return None
    try:
        member = bot.get_chat_member(c["id"], uid)
    except Exception as e:
        logging.warning("Falha ao consultar inscrição: %s", type(e).__name__)
        raise MembershipUnavailable() from e
    return member.status in ("member", "administrator", "creator") or (
        member.status == "restricted" and bool(getattr(member, "is_member", False)))

JOIN_TEXT = ("A campanha do Flávio Bolsonaro criou um bot no Telegram para facilitar o download de conteúdos pró-Flávio Bolsonaro. "
    "Agora você poderá baixar vídeos e fotos e republicar nas suas redes, ajudando na eleição do nosso próximo presidente Flávio Bolsonaro. "
    "Seja rápido. Estamos correndo contra o relógio. Temos poucos dias até domingo, 25.\n\n"
    "O bot baixa vídeos e fotos de X, Instagram, YouTube, TikTok, Pinterest, Kwai e Facebook.\n\n"
    "Para ter acesso ao serviço, entre no canal do Flaviômetro. Lá você acompanha a causa e recebe mais materiais.\n\n"
    "Depois de entrar, toque em “Já entrei” e o download será liberado. Você só faz isso uma vez e poderá baixar quantas vezes quiser.")

def ask_join(m):
    from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
    c = load_chan(); kb = InlineKeyboardMarkup()
    if c.get("invite"): kb.add(InlineKeyboardButton("📢 Entrar no canal", url=c["invite"]))
    kb.add(InlineKeyboardButton("✅ Já entrei", callback_data="entrei"))
    bot.send_message(m.chat.id, JOIN_TEXT, reply_markup=kb)

def is_owner(uid): return uid == load_acl().get("owner")

def authorized(m):
    if m.chat.type == "channel":
        register_channel(m.chat); set_channel(m.chat); return True
    if is_public(m): return True
    if m.from_user is None or m.chat.type != "private": return False
    uid = m.from_user.id
    if load_acl().get("owner") is not None and not is_owner(uid):
        try:
            ok = in_channel(uid)
        except MembershipUnavailable:
            bot.reply_to(m, MEMBERSHIP_ERROR)
            return False
        if ok: return True
        if ok is None:
            bot.reply_to(m, "O bot ainda está sendo configurado. Tente de novo daqui a pouco. 🙏"); return False
        urls = URL_RE.findall(m.text or m.caption or "")
        logging.info(f"fora do canal: {uid} (@{m.from_user.username}) pediu {urls or m.text!r}; pedindo para entrar")
        if urls: PENDING[uid] = m
        ask_join(m); return False
    acl = load_acl()
    if acl.get("owner") is None:
        acl = {"owner": uid, "allowed": [uid]}
        json.dump(acl, open(ACL, "w"), indent=2)
        logging.info(f"Dono registrado: {uid} (@{m.from_user.username})")
        bot.send_message(m.chat.id, "🔒 Você foi registrado como dono deste bot. Só você (e quem você liberar) pode usá-lo.")
        return True
    if uid == acl["owner"] or uid in acl.get("allowed", []): return True
    logging.info(f"Acesso negado: {uid} (@{m.from_user.username})")
    bot.reply_to(m, "Desculpe, este bot está restrito no momento e só atende o dono. 🙏")
    return False

def host_of(url):
    return re.sub(r"^www\.|^m\.|^mobile\.", "", requests.utils.urlparse(url).netloc.lower().split(":")[0])

def detect(url):
    h = host_of(url)
    for site, (_, rx) in SITES.items():
        if re.search(rx, h): return site
    return None

def resolve_short(url):
    if host_of(url) in SHORT_HOSTS:
        try:
            r = requests.get(url, headers={"User-Agent": UA}, allow_redirects=True, timeout=20)
            return r.url
        except Exception as e:
            logging.warning(f"falha ao resolver {url}: {e}")
    return url

def describe(site, url):
    name = SITES[site][0]; u = url.lower()
    if site == "instagram":
        if "/stories/highlights/" in u or "/s/" in u: return f"destaque do {name}"
        if "/stories/" in u: return f"stories do {name}"
        if "/reel" in u or "/tv/" in u: return f"reel do {name}"
        if "/p/" in u: return f"post do {name}"
        return f"conteúdo do {name}"
    if site == "pinterest": return f"pin do {name}"
    if site == "x": return f"mídia do {name}"
    return f"vídeo do {name}"

class FetchError(Exception):
    def __init__(self, msg, detail=""):
        super().__init__(msg); self.detail = detail

def cookie_for(site):
    p = f"{COOKIES}/{site}.txt"
    return p if os.path.isfile(p) and os.path.getsize(p) > 0 else None

def media_files(d):
    return sorted(f for f in glob.glob(f"{d}/**/*", recursive=True)
                  if os.path.isfile(f) and f.lower().endswith(VIDEO_EXT + IMAGE_EXT + (".gif",)))

OUT_TMPL = "%(uploader_id,uploader|NA).40B_%(id).60B_%(autonumber)s.%(ext)s"
YT_ARGS = ["--no-playlist", "--js-runtimes", "bun", "--extractor-args", "youtube:player_client=mweb,web_embedded,default"]

def ytdlp_http_args(site):
    # Facebook pode bloquear a extração quando a requisição não imita um navegador.
    return ["--impersonate", "chrome-99"] if site == "facebook" else ["--user-agent", UA]

def ytdlp_base(site, d):
    cmd = [YTDLP, "--no-warnings", "--no-progress", "-o", f"{d}/{OUT_TMPL}"] + ytdlp_http_args(site)
    if site == "youtube": cmd += YT_ARGS
    c = cookie_for(site)
    if c: cmd += ["--cookies", c]
    return cmd

def run_ytdlp(site, url, d):
    cmd = [YTDLP, "--no-warnings", "--no-progress", "-o", f"{d}/{OUT_TMPL}",
           "--merge-output-format", "mp4", "--write-info-json", "--no-playlist"] + ytdlp_http_args(site)
    if site == "youtube":
        cmd += YT_ARGS + ["-S", "res:1080,fps,vcodec:h264,acodec:m4a",
                "-f", "bv*[filesize<42M][format_id!$=-sr]+ba[abr<=160]/bv*[filesize_approx<42M][format_id!$=-sr]+ba[abr<=160]"
                      "/b[filesize<49M]/bv*[height<=720][format_id!$=-sr]+ba[abr<=160]/bv*+ba/b"]
    else:
        cmd += ["-f", "bv*+ba/b", "-S", "vcodec:h264,res"]
    c = cookie_for(site)
    if c: cmd += ["--cookies", c]
    r = subprocess.run(cmd + [url], capture_output=True, text=True, timeout=1200)
    return r.stdout + r.stderr

SUB_MANUAL = "pt.*,en.*,por.*,eng.*"
SUB_AUTO = {"youtube": "pt-orig,en-orig"}
SUB_PREF = ["pt-BR", "pt", "pt-PT", "por", "en", "en-US", "en-GB", "eng"]

def sub_files(d):
    return sorted(f for f in glob.glob(f"{d}/**/*.srt", recursive=True) if os.path.isfile(f))

def fetch_subs(site, url, d):
    base = ytdlp_base(site, d) + ["--skip-download", "--ignore-errors", "--sleep-subtitles", "1",
                                  "--convert-subs", "srt", "--sub-format", "srt/vtt/best"]
    passes = [["--write-subs", "--sub-langs", SUB_MANUAL],
              ["--write-auto-subs", "--sub-langs", SUB_AUTO.get(site, SUB_MANUAL)]]
    for extra in passes:
        try:
            r = subprocess.run(base + extra + [url], capture_output=True, text=True, timeout=180)
            if r.returncode: logging.info(f"legendas ({extra[0]}): {(r.stderr or '')[-300:]}")
        except Exception as e:
            logging.warning(f"legendas: falha ignorada: {e}")
        if sub_files(d): break
    picked = {}
    def rank(lang):
        return SUB_PREF.index(lang) if lang in SUB_PREF else (len(SUB_PREF) + (lang.endswith("-orig")))
    for f in sub_files(d):
        lang = f[:-4].rsplit(".", 1)[-1]
        key = "pt" if lang.lower().startswith(("pt", "por")) else "en" if lang.lower().startswith(("en", "eng")) else None
        if not key or os.path.getsize(f) < 20: continue
        if key not in picked or rank(lang.replace("-orig", "")) < rank(picked[key].rsplit(".", 2)[-2].replace("-orig", "")):
            picked[key] = f
    return [(k, picked[k]) for k in ("pt", "en") if k in picked]


def metadata_records(info):
    # gallery-dl retorna listas [tipo, URL?, metadados]; yt-dlp usa dicionários.
    if isinstance(info, dict):
        yield info
        yield from metadata_records(info.get("entries"))
    elif isinstance(info, (list, tuple)):
        for item in info:
            if isinstance(item, (dict, list, tuple)):
                yield from metadata_records(item)


def caption_from_metadata(info):
    records = list(metadata_records(info))
    # O texto completo tem preferência sobre o título de um álbum ou vídeo.
    for keys in (("description", "caption", "content", "text"), ("title",)):
        for record in records:
            for key in keys:
                value = record.get(key)
                if isinstance(value, (list, tuple)):
                    value = "\n".join(item for item in value if isinstance(item, str))
                if not isinstance(value, str):
                    continue
                value = htmlmod.unescape(value)
                value = "\n".join(line.rstrip() for line in value.splitlines()).strip()
                if value:
                    return value
    return ""


def job_directory(files):
    relative = os.path.relpath(os.path.dirname(files[0]), OUT).split(os.sep)
    if len(relative) >= 2 and relative[0] != "..":
        return os.path.join(OUT, *relative[:2])
    return None


def fetch_post_caption(site, url, directory=None):
    # Reaproveita o texto extraído no download, sem outra consulta à rede social.
    if directory:
        for path in sorted(glob.glob(os.path.join(directory, "**", "*.json"), recursive=True)):
            try:
                with open(path, encoding="utf-8") as source:
                    caption = caption_from_metadata(json.load(source))
                if caption:
                    return caption
            except (OSError, ValueError):
                continue
    cookie = cookie_for(site)
    commands = [
        [YTDLP, "--no-warnings", "--no-progress", "--skip-download", "--dump-single-json", "--no-playlist"]
        + ytdlp_http_args(site) + (YT_ARGS if site == "youtube" else []),
        [GALLERYDL, "--dump-json", "-o", "user-agent=" + UA],
    ]
    if cookie:
        for command in commands:
            command += ["--cookies", cookie]
    for command in commands:
        try:
            result = subprocess.run(command + [url], capture_output=True, text=True, timeout=35)
            if result.returncode and not result.stdout.strip():
                continue
            raw = result.stdout.strip()
            candidates = []
            try:
                candidates.append(json.loads(raw))
            except Exception:
                for line in raw.splitlines():
                    try: candidates.append(json.loads(line))
                    except Exception: continue
            for info in candidates:
                caption = caption_from_metadata(info)
                if caption:
                    return caption
        except Exception as e:
            logging.info("metadados da publicação indisponíveis via %s: %s", command[0], type(e).__name__)
    try:
        response = requests.get(url, headers={"User-Agent": UA}, timeout=20)
        response.raise_for_status()
        tags = re.findall(r"<meta\b[^>]*>", response.text, re.I)
        meta = {}
        for tag in tags:
            attrs = dict((m.group(1).lower(), htmlmod.unescape(m.group(3)))
                         for m in re.finditer(r"""([:\w-]+)\s*=\s*(["'])(.*?)\2""", tag, re.I))
            name = (attrs.get("property") or attrs.get("name") or "").lower()
            if name in ("og:description", "twitter:description", "description", "og:title", "twitter:title"):
                meta.setdefault(name, attrs.get("content", ""))
        for key in ("og:description", "twitter:description", "description", "og:title", "twitter:title"):
            caption = caption_from_metadata({"description": meta.get(key, "")})
            # Páginas de login e descrições genéricas não são texto da publicação.
            if caption and not re.search(
                    r"^(?:Instagram|Facebook|YouTube|TikTok|Pinterest|Kwai|X)$|"
                    r"(?:log ?in|sign in|entr(?:ar|e)|iniciar sess[aã]o).{0,60}(?:facebook|instagram)|"
                    r"(?:facebook|instagram).{0,60}(?:log ?in|sign in|entr(?:ar|e)|iniciar sess[aã]o)",
                    caption, re.I):
                return caption
    except Exception as e:
        logging.info("metadados da publicação indisponíveis via página: %s", type(e).__name__)
    return ""

def send_post_caption(chat_id, caption, reply_to):
    prefix = "📝 Texto da publicação:\n"
    remaining = caption
    while remaining:
        # Conta unidades UTF-16 para manter margem mesmo com muitos emojis.
        limit = 4000 - len(prefix.encode("utf-16-le")) // 2
        part = remaining.encode("utf-16-le")[:limit * 2].decode("utf-16-le", errors="ignore")
        if len(part) < len(remaining):
            split_at = max(part.rfind("\n"), part.rfind(" "))
            if split_at >= len(part) // 2:
                part = part[:split_at + 1]
        remaining = remaining[len(part):]
        message = prefix + part
        retry(lambda message=message: bot.send_message(
            chat_id, message, reply_to_message_id=reply_to,
            allow_sending_without_reply=True, parse_mode=None), "texto da publicação")
        prefix = ""

def run_gallerydl(site, url, d):
    cmd = [GALLERYDL, "--no-part", "--write-info-json", "-D", d, "-o", "user-agent=" + UA]
    c = cookie_for(site)
    if c: cmd += ["--cookies", c]
    r = subprocess.run(cmd + [url], capture_output=True, text=True, timeout=1200)
    return r.stdout + r.stderr

def run_instaloader(site, url, d):
    import instaloader, http.cookiejar
    sc = re.search(r"/(?:p|reels?|tv)/([A-Za-z0-9_-]+)", url)
    if not sc: return "[instaloader] link sem shortcode"
    L = instaloader.Instaloader(dirname_pattern=d, filename_pattern="{owner_username}_{shortcode}", quiet=True,
                                download_video_thumbnails=False, download_geotags=False, download_comments=False,
                                save_metadata=False, compress_json=False, post_metadata_txt_pattern="")
    c = cookie_for(site)
    if c:
        jar = http.cookiejar.MozillaCookieJar(c); jar.load(ignore_discard=True, ignore_expires=True)
        L.context._session.cookies.update(jar)
    post = instaloader.Post.from_shortcode(L.context, sc.group(1))
    L.download_post(post, target=sc.group(1))
    with open(os.path.join(d, "post.info.json"), "w", encoding="utf-8") as target:
        json.dump({"caption": post.caption or ""}, target, ensure_ascii=False)
    return ""

def kwai_fallback(url, d):
    h = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9"}, timeout=30).text
    pid = re.search(r"/video/(\d+)", url) or re.search(r'og:url"[^>]*content="[^"]*/video/(\d+)', h)
    pid = pid.group(1) if pid else None
    cand = []
    if pid:
        cand += re.findall(r'src="(https?://[^"]+\.mp4[^"]*)"[^>]*photo-id="%s"' % pid, h)
    m = re.search(r'property="og:video(?::url|:secure_url)?"[^>]*content="([^"]+)"', h)
    if m: cand.append(m.group(1))
    img = re.search(r'property="og:image"[^>]*content="[^"]*/([A-Za-z0-9+/=]{20,}?)_', h)
    if img:
        key = re.escape(img.group(1))
        allmp4 = [u.replace("\\u002F", "/") for u in re.findall(r'https?:(?:\\u002F|/)[^"\s]+?\.mp4[^"\s]*', h)]
        cand += sorted({u for u in allmp4 if re.search(key, u)}, key=lambda u: "_b_B" not in u)
    if not cand:
        raise FetchError("Não encontrei o vídeo nessa página do Kwai.")
    for v in dict.fromkeys(htmlmod.unescape(c) for c in cand):
        try:
            out = f"{d}/kwai_{pid or uuid.uuid4().hex[:8]}.mp4"
            with requests.get(v, headers={"User-Agent": UA, "Referer": "https://www.kwai.com/"}, stream=True, timeout=60) as r:
                r.raise_for_status()
                with open(out, "wb") as fh:
                    for chunk in r.iter_content(1 << 16): fh.write(chunk)
            if os.path.getsize(out) > 10000: return
        except Exception as e:
            logging.warning(f"kwai: falha em {v[:80]}: {e}")
    raise FetchError("Achei o vídeo do Kwai, mas o download falhou.")

LOGIN_RX = re.compile(r"login|log in|cookies|rate.?limit|401|403|private|checkpoint|authenticat|not available|requires", re.I)

def fetch(url):
    site, files, _ = fetch_with_subs(url)
    return site, files

def fetch_with_subs(url, include_subs=True):
    url = resolve_short(url.strip().rstrip(").,;!>"))
    site = detect(url)
    if not site: raise FetchError("Esse site não é suportado.")
    tag = time.strftime("%Y%m%d-%H%M%S") + "_" + uuid.uuid4().hex[:6]
    d = f"{OUT}/{site}/{tag}"; os.makedirs(d, exist_ok=True)
    u = url.lower(); log = ""
    if site == "instagram":
        steps = ["ytdlp", "instaloader", "gallerydl"] if ("/reel" in u or "/tv/" in u) else ["instaloader", "gallerydl", "ytdlp"]
        if "/stories/" in u or "/s/" in u: steps = ["gallerydl", "ytdlp"]
    elif site == "kwai":
        steps = ["ytdlp", "kwai"]
    elif site == "youtube":
        steps = ["ytdlp", "ytdlp"]
    else:
        steps = ["ytdlp", "gallerydl"]
    for s in steps:
        try:
            if s == "ytdlp": log += run_ytdlp(site, url, d)
            elif s == "gallerydl": log += run_gallerydl(site, url, d)
            elif s == "instaloader": log += run_instaloader(site, url, d)
            elif s == "kwai": kwai_fallback(url, d)
        except FetchError: raise
        except Exception as e:
            log += f"\n[{s}] {e}"
        files = media_files(d)
        if files:
            subs = []
            if include_subs and any(f.lower().endswith(VIDEO_EXT) for f in files):
                try: subs = fetch_subs(site, url, d)
                except Exception as e: logging.warning(f"legendas: falha ignorada: {e}")
            return site, files, subs
    logging.warning(f"falha {url}: {log[-1500:]}")
    shutil.rmtree(d, ignore_errors=True)
    if site == "instagram" and (not cookie_for("instagram") or LOGIN_RX.search(log)):
        raise FetchError("O Instagram exige login para esse conteúdo. 🔐 É preciso colocar os cookies de uma conta logada "
                         "(arquivo instagram.txt) no computador do bot. Stories e destaques sempre precisam disso.", log)
    if site == "facebook" and re.search(r"facebook\.com/login|log ?in (?:required|to)|sign in|use --cookies", log, re.I):
        raise FetchError("O Facebook redirecionou o link para a tela de login. Não consegui acessar esse vídeo pelo bot.", log)
    if cookie_for(site) is None and re.search(r"log ?in (?:required|to)|sign in|requires? (?:login|auth)|age.restrict|use --cookies", log, re.I):
        raise FetchError(f"O {SITES[site][0]} pediu login para esse conteúdo. Ele pode ser privado ou restrito por idade.", log)
    raise FetchError("Não consegui baixar. O link pode não ter mídia, ser privado ou ter sido removido.", log)

def shrink(path):
    dur = float(subprocess.run(["ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",path],capture_output=True,text=True).stdout or 0)
    if not dur: return None
    kbps = int((45 * 8 * 1024) / dur) - 128
    if kbps < 150: return None
    out = path.rsplit(".",1)[0] + "_tg.mp4"
    subprocess.run(["ffmpeg","-y","-i",path,"-vf","scale=-2:'min(720,ih)'","-c:v","libx264","-b:v",f"{kbps}k","-preset","veryfast","-c:a","aac","-b:a","128k",out],capture_output=True,timeout=1800)
    return out if os.path.exists(out) and os.path.getsize(out) < LIMIT else None

def to_jpg(path):
    if path.lower().endswith((".jpg", ".jpeg", ".png")): return path
    out = path.rsplit(".", 1)[0] + ".jpg"
    subprocess.run(["ffmpeg", "-y", "-i", path, "-q:v", "2", out], capture_output=True, timeout=120)
    return out if os.path.exists(out) else path

def prepare(files, notify):
    items, warns = [], []
    for f in files:
        size, low = os.path.getsize(f), f.lower()
        if low.endswith(IMAGE_EXT):
            j = to_jpg(f)
            items.append(("doc" if os.path.getsize(j) > PHOTO_LIMIT else "photo", j))
        elif low.endswith(VIDEO_EXT):
            if size > LIMIT:
                notify("📦 O vídeo passa de 50 MB, comprimindo para caber no Telegram...")
                s = shrink(f)
                if not s:
                    warns.append(f"⚠️ O vídeo é grande demais para o Telegram mesmo comprimido. Ficou salvo no computador em {f}")
                    continue
                f = s
            items.append(("video", f))
        elif size <= LIMIT:
            items.append(("doc", f))
        else:
            warns.append(f"⚠️ Arquivo grande demais para o Telegram. Ficou salvo em {f}")
    return items, warns

from telebot import apihelper
apihelper.SESSION_TIME_TO_LIVE = 120
apihelper.CONNECT_TIMEOUT = 20
apihelper.READ_TIMEOUT = 300

def vmeta(f):
    try:
        out = subprocess.run(["ffprobe","-v","error","-select_streams","v:0","-show_entries","stream=width,height:format=duration",
                              "-of","default=nw=1",f],capture_output=True,text=True,timeout=30).stdout
        d = dict(l.split("=",1) for l in out.split() if "=" in l)
        return dict(width=int(d.get("width",0)) or None, height=int(d.get("height",0)) or None,
                    duration=int(float(d.get("duration",0))) or None)
    except Exception: return {}

def retry(fn, desc, tries=3):
    for n in range(1, tries + 1):
        try:
            logging.info(f"enviando {desc} (tentativa {n})")
            r = fn(); logging.info(f"enviado {desc}"); return r
        except Exception as e:
            logging.warning(f"falha ao enviar {desc}: {e}")
            if n == tries: raise
            time.sleep(3 * n)

def send_items(chat_id, items, reply_to):
    group = [(k, f) for k, f in items if k in ("photo", "video")]
    docs = [f for k, f in items if k == "doc"]
    if len(group) == 1:
        k, f = group[0]
        def one():
            with open(f, "rb") as fh:
                if k == "photo": return bot.send_photo(chat_id, fh, timeout=300, reply_to_message_id=reply_to, allow_sending_without_reply=True)
                return bot.send_video(chat_id, fh, supports_streaming=True, timeout=300, reply_to_message_id=reply_to,
                                      allow_sending_without_reply=True, **vmeta(f))
        retry(one, os.path.basename(f))
    for i in range(0, len(group) if len(group) > 1 else 0, 10):
        chunk = group[i:i + 10]
        if len(chunk) == 1:
            send_items(chat_id, chunk, reply_to); continue
        def grp(chunk=chunk, i=i):
            handles = [open(f, "rb") for _, f in chunk]
            try:
                media = [InputMediaPhoto(h) if k == "photo" else InputMediaVideo(h, supports_streaming=True, **vmeta(f))
                         for (k, f), h in zip(chunk, handles)]
                return bot.send_media_group(chat_id, media, timeout=600, reply_to_message_id=reply_to if i == 0 else None,
                                            allow_sending_without_reply=True)
            finally:
                for h in handles: h.close()
        retry(grp, f"álbum com {len(chunk)} itens")
    for f in docs:
        def doc(f=f):
            with open(f, "rb") as fh:
                return bot.send_document(chat_id, fh, timeout=300, reply_to_message_id=reply_to, allow_sending_without_reply=True)
        retry(doc, os.path.basename(f))

@bot.message_handler(commands=["meuid"])
def meuid(m):
    bot.reply_to(m, f"Seu ID no Telegram é {m.from_user.id}")

HELP = ("Olá! Me mande um link que eu baixo na melhor qualidade e te envio aqui:\n"
        "• Instagram: reels, vídeos, fotos, carrosséis, stories e destaques\n"
        "• X (Twitter): vídeos e fotos\n• YouTube: vídeos\n• Pinterest: fotos e vídeos\n"
        "• TikTok: vídeos\n• Kwai: vídeos\n• Facebook: vídeos\n\nQuando houver texto na publicação, envio junto com a mídia. Se o vídeo tiver legenda disponível, também envio o arquivo de legenda.\nStories e destaques do Instagram precisam de cookies de login configurados.")

def recheck(uid, chat_id):
    try:
        ok = in_channel(uid)
    except MembershipUnavailable:
        bot.send_message(chat_id, MEMBERSHIP_ERROR)
        return
    logging.info(f"/entrei de {uid}: no canal={ok}")
    if not ok:
        c = load_chan()
        bot.send_message(chat_id, "Ainda não te encontrei no canal. 🤔 Entre pelo botão e tente de novo." +
                         (f"\n{c['invite']}" if c.get("invite") else "")); return
    m = PENDING.pop(uid, None)
    if m:
        bot.send_message(chat_id, "✅ Pronto, acesso liberado! Baixando o seu link...")
        handle(m)
    else:
        bot.send_message(chat_id, "✅ Pronto, acesso liberado! Agora é só me mandar um link.")

@bot.message_handler(commands=["entrei"])
def entrei(m):
    if m.chat.type != "private": return
    recheck(m.from_user.id, m.chat.id)

@bot.callback_query_handler(func=lambda c: c.data == "entrei")
def entrei_cb(c):
    bot.answer_callback_query(c.id)
    recheck(c.from_user.id, c.message.chat.id)

@bot.message_handler(commands=["canal"])
def canal(m):
    if m.chat.type != "private" or not is_owner(m.from_user.id): return
    args = (m.text or "").split()[1:]
    if not args:
        c = load_chan(); bot.reply_to(m, f"Canal atual: {c or 'nenhum'}"); return
    try:
        a = args[0]
        if "t.me/+" in a or "joinchat" in a:
            bot.reply_to(m, "Link privado não dá pra ler direto. Faça uma postagem qualquer no canal (com o bot de admin) que eu reconheço ele sozinho."); return
        a = int(a) if a.lstrip("-").isdigit() else "@" + a.split("t.me/")[-1].lstrip("@").strip("/")
        chat = bot.get_chat(a)
        set_channel(chat, invite=args[1] if len(args) > 1 else None)
        bot.reply_to(m, f"✅ Canal obrigatório: {chat.title}")
    except Exception as e:
        bot.reply_to(m, f"Não consegui acessar esse canal: {e}")

@bot.my_chat_member_handler()
def added(u):
    if u.chat.type == "channel" and u.new_chat_member.status == "administrator":
        set_channel(u.chat)

@bot.message_handler(commands=["start", "help"])
def start(m):
    if not authorized(m): return
    bot.reply_to(m, HELP)

@bot.channel_post_handler(func=lambda m: (register_channel(m.chat), set_channel(m.chat), False)[-1] if not (m.text or m.caption) else True, content_types=["text","photo","video","document","audio","animation","voice","video_note","sticker","poll","location","contact"])
@bot.message_handler(func=lambda m: bool(m.text or m.caption), content_types=["text","photo","video","document","audio","animation","voice","video_note","sticker","poll","location","contact"])
def handle(m):
    if not authorized(m): return
    public = m.chat.type != "private"
    text = m.text or m.caption or ""
    urls = [u for u in URL_RE.findall(text)]
    if public:
        urls = [u for u in urls if detect(resolve_short(u))]
        if not urls: return
    if not urls:
        bot.reply_to(m, "Não encontrei nenhum link na sua mensagem. Mande um link do Instagram, X, YouTube, Pinterest, TikTok ou Kwai.")
        return
    for url in urls:
        site = detect(resolve_short(url))
        if not site:
            bot.reply_to(m, f"Esse link não é de um site suportado: {url}\nSuporto Instagram, X, YouTube, Pinterest, TikTok, Kwai e Facebook.")
            continue
        logging.info(f"pedido de {m.from_user.id if m.from_user else m.chat.title} [{m.chat.type} {m.chat.id}]: {url} ({site})")
        msg = bot.reply_to(m, f"⏳ Baixando {describe(site, url)}...")
        notify = lambda t: bot.edit_message_text(t, m.chat.id, msg.message_id)
        files = []
        try:
            site, files, subs = fetch_with_subs(url, include_subs=False)
            notify(f"📤 Enviando {len(files)} arquivo(s)...")
            items, warns = prepare(files, notify)
            if items: send_items(m.chat.id, items, m.message_id)
            if items:
                notify("🔎 Buscando o texto da publicação...")
                try:
                    post_caption = fetch_post_caption(site, url, job_directory(files))
                    if post_caption: send_post_caption(m.chat.id, post_caption, m.message_id)
                    else: logging.info("texto da publicação indisponível (%s)", site)
                except Exception as e: logging.warning("texto da publicação não enviado: %s", type(e).__name__)
                if any(f.lower().endswith(VIDEO_EXT) for f in files):
                    notify("📝 Verificando legendas do vídeo...")
                    try: subs = fetch_subs(site, url, job_directory(files))
                    except Exception as e: logging.warning("legendas indisponíveis: %s", type(e).__name__)
            for lang, f in subs:
                try:
                    def sub(f=f, lang=lang):
                        with open(f, "rb") as fh:
                            return bot.send_document(m.chat.id, fh, caption=f"📝 Legenda ({lang})", timeout=120,
                                                     reply_to_message_id=m.message_id, allow_sending_without_reply=True)
                    retry(sub, os.path.basename(f))
                except Exception as e: logging.warning(f"legenda não enviada: {e}")
            for w in warns: bot.send_message(m.chat.id, w)
            bot.delete_message(m.chat.id, msg.message_id)
        except FetchError as e:
            notify(f"❌ {e}")
        except Exception as e:
            logging.exception("erro")
            try: notify(f"❌ Erro ao processar o link. Detalhe: {str(e)[:300]}")
            except Exception: pass
        finally:
            if files:
                job_dir = job_directory(files)
                if job_dir: shutil.rmtree(job_dir, ignore_errors=True)

LAST_POLL = [time.time()]
_orig_get_updates = apihelper.get_updates
def _get_updates_hb(*a, **k):
    r = _orig_get_updates(*a, **k)
    LAST_POLL[0] = time.time()
    return r
apihelper.get_updates = _get_updates_hb

def watchdog():
    import threading
    def loop():
        while True:
            time.sleep(10)
            idle = time.time() - LAST_POLL[0]
            if idle > 60:
                logging.warning(f"polling travado há {int(idle)}s, reiniciando o bot")
                os._exit(1)
    threading.Thread(target=loop, daemon=True).start()

if __name__ == "__main__":
    watchdog()
    while True:
        try:
            logging.info("Bot iniciado; versão %s", os.environ.get("RAILWAY_GIT_COMMIT_SHA", "local"))
            offset = None
            polling_logged = False
            while True:
                try:
                    ups = bot.get_updates(offset=offset, timeout=20, long_polling_timeout=20, allowed_updates=["message", "channel_post", "callback_query", "my_chat_member"])
                    LAST_POLL[0] = time.time()
                    if not polling_logged:
                        logging.info("Telegram conectado; polling ativo")
                        polling_logged = True
                except Exception as e:
                    logging.warning(f"getUpdates falhou: {e}"); time.sleep(3); continue
                for u in ups or []:
                    c = (u.channel_post or u.message or getattr(u, "my_chat_member", None))
                    c = getattr(c, "chat", None)
                    if c is not None and c.type != "private": logging.info(f"update de {c.type} {c.id} ({c.title})")
                if ups:
                    offset = ups[-1].update_id + 1
                    bot.process_new_updates(ups)
        except Exception:
            logging.exception("polling caiu, reiniciando")
            time.sleep(5)

