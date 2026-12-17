import hmac
import os, re, glob, json, shutil, subprocess, time, uuid, logging, threading, socket, ipaddress, html as htmlmod
from urllib.parse import urlparse, urljoin
from tempfile import TemporaryDirectory

import requests
import telebot
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, InputMediaVideo, WebAppInfo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("flaviobot")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
if not TOKEN:
    # Sem token não há como funcionar; mensagem clara no log em vez de KeyError.
    logging.critical("TELEGRAM_BOT_TOKEN não configurado no ambiente. Configure a variável no Railway.")
    raise SystemExit(2)
class RedactToken(logging.Filter):
    # Erros de rede do requests trazem a URL da API, que contém o token. Nunca grava o token no log.
    RX = re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}")
    def filter(self, record):
        msg = record.getMessage()
        if record.exc_info and record.exc_info[1] is not None:
            import traceback
            msg = f"{msg}\n{''.join(traceback.format_exception(*record.exc_info))}"
            record.exc_info = None; record.exc_text = None
        record.msg = self.RX.sub("bot<TOKEN>", msg.replace(TOKEN, "<TOKEN>")); record.args = ()
        return True

for _h in logging.getLogger().handlers: _h.addFilter(RedactToken())
# Segredos são fornecidos apenas pelo ambiente da hospedagem.
WORKERS = max(2, int(os.environ.get("WORKERS", "8")))
bot = telebot.TeleBot(TOKEN, threaded=True, num_threads=WORKERS)
APP_DIR = os.path.dirname(os.path.abspath(__file__))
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
        shutil.copyfile(os.path.join(APP_DIR, name), dst)

def _env_int(name):
    v = os.environ.get(name, "").strip()
    return int(v) if v.lstrip("-").isdigit() else None

# Dono definido por variável de ambiente ou pelo allowed.json do repositório.
# Nunca é registrado automaticamente a partir de quem mandar a primeira mensagem.
def _repo_json(name, default):
    try:
        with open(os.path.join(APP_DIR, name), encoding="utf-8") as fh: return json.load(fh)
    except Exception: return default

OWNER_ID = _env_int("OWNER_ID") or _repo_json("allowed.json", {}).get("owner")

# Limpa downloads antigos deixados por reinícios anteriores.
for _old in glob.glob(os.path.join(OUT, "*", "*")):
    try:
        if time.time() - os.path.getmtime(_old) > 3600: shutil.rmtree(_old, ignore_errors=True)
    except OSError: pass

MAX_JOBS = max(1, int(os.environ.get("MAX_JOBS", "3")))
JOBS = threading.BoundedSemaphore(MAX_JOBS)
STARTED = time.time()
STATS = {"ok": {}, "fail": {}, "streak": {}, "last_error": {}}
STATS_LOCK = threading.Lock()

LIMIT = 49 * 1024 * 1024
PHOTO_LIMIT = 10 * 1024 * 1024
AUDIO_DIR = os.path.join(BASE, "audio")
AUDIO_TTL = 30 * 60
AUDIO_CACHE_LIMIT = 512 * 1024 * 1024
AUDIO_LOCK = threading.Lock()
AUDIO_ACTIVE = set()
os.makedirs(AUDIO_DIR, exist_ok=True)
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
FILE_LOCK = threading.Lock()

def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh: return json.load(fh)
    except Exception: return default

def _write_json(path, data):
    # Escrita atômica: um reinício no meio da gravação não corrompe a configuração.
    with FILE_LOCK:
        tmp = f"{path}.{uuid.uuid4().hex[:6]}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh: json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)

def load_acl():
    data = _read_json(ACL, {})
    allowed = set(data.get("allowed", [])) | set(_repo_json("allowed.json", {}).get("allowed", []))
    if OWNER_ID: allowed.add(OWNER_ID)
    return {"owner": OWNER_ID, "allowed": sorted(allowed)}

OPEN = os.path.join(BASE, "open_chats.json")

def load_open():
    ids = set(_read_json(OPEN, [])) | set(_repo_json("open_chats.json", []))
    extra = os.environ.get("OPEN_CHATS", "")
    ids |= {int(x) for x in re.findall(r"-?\d+", extra)}
    c = load_chan()
    if c.get("id"): ids.add(c["id"])
    return ids

def register_channel(chat):
    # Só o canal oficial (e o grupo de comentários vinculado a ele) é registrado.
    if chat.id != load_chan().get("id"): return
    ids = set(_read_json(OPEN, [])); new = {chat.id}
    try:
        linked = getattr(bot.get_chat(chat.id), "linked_chat_id", None)
        if isinstance(linked, int): new.add(linked)
    except Exception as e: logger.warning("get_chat falhou: %s", type(e).__name__)
    if not new <= ids:
        _write_json(OPEN, sorted(ids | new))
        logger.info("canal aberto registrado: %s + %s", chat.id, new - {chat.id})

def is_public(m):
    return m.chat.type in ("channel", "group", "supergroup") and m.chat.id in load_open()

CHAN = os.path.join(BASE, "channel.json")
PENDING = {}

def load_chan():
    c = _read_json(CHAN, {}) or _repo_json("channel.json", {})
    env_id = _env_int("CHANNEL_ID")
    if env_id: c = dict(c, id=env_id)
    if os.environ.get("CHANNEL_INVITE"): c = dict(c, invite=os.environ["CHANNEL_INVITE"])
    return c

def save_chan(c): _write_json(CHAN, c)

def set_channel(chat, invite=None, by_owner=False):
    c = load_chan()
    # Sem ação explícita do dono, o canal obrigatório não pode ser trocado.
    if c.get("id") and c["id"] != chat.id and not by_owner: return
    before = dict(c)
    c.update(id=chat.id, title=getattr(chat, "title", "") or c.get("title", ""))
    if invite: c["invite"] = invite
    elif getattr(chat, "username", None): c["invite"] = f"https://t.me/{chat.username}"
    elif not c.get("invite"):
        try: c["invite"] = bot.export_chat_invite_link(chat.id)
        except Exception as e: logger.warning("sem link de convite: %s", type(e).__name__)
    if c != before:
        save_chan(c); logger.info("canal obrigatório: %s", c)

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

JOIN_TEXT = ("📲 <b>Baixe vídeos e fotos das redes sociais de forma rápida, fácil e gratuita!</b>\n\n"
    "Este bot foi criado para facilitar o download de vídeos e fotos, permitindo que você salve e compartilhe seus conteúdos favoritos.\n\n"
    "Para liberar o acesso gratuito ao bot, basta seguir o canal oficial do Capitão Assumção no Telegram. Você só precisa fazer isso uma única vez!\n\n"
    "👉 <b>Siga o canal agora:</b> https://t.me/depcapitaoassumcao\n\n"
    "✅ Depois, retorne ao bot, clique em <b>“Já entrei”</b> e aproveite todas as funcionalidades!")

def ask_join(m):
    from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
    c = load_chan(); kb = InlineKeyboardMarkup()
    if c.get("invite"): kb.add(InlineKeyboardButton("📢 Entrar no canal", url=c["invite"]))
    kb.add(InlineKeyboardButton("✅ Já entrei", callback_data="entrei"))
    bot.send_message(m.chat.id, JOIN_TEXT, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)

def is_owner(uid): return uid == load_acl().get("owner")

def authorized(m):
    if m.chat.type == "channel":
        register_channel(m.chat)
        return is_public(m)
    if is_public(m): return True
    if m.from_user is None or m.chat.type != "private": return False
    uid = m.from_user.id
    acl = load_acl()
    if acl.get("owner") is None:
        # Configuração ausente: ninguém vira dono por acidente. O bot fica fechado.
        logger.error("OWNER_ID não configurado; acesso privado bloqueado para %s", uid)
        bot.reply_to(m, "O bot ainda está sendo configurado. Tente de novo daqui a pouco. 🙏")
        return False
    if uid in acl.get("allowed", []): return True
    try:
        ok = in_channel(uid)
    except MembershipUnavailable:
        bot.reply_to(m, MEMBERSHIP_ERROR)
        return False
    if ok: return True
    if ok is None:
        bot.reply_to(m, "O bot ainda está sendo configurado. Tente de novo daqui a pouco. 🙏"); return False
    urls = URL_RE.findall(m.text or m.caption or "")
    logger.info("fora do canal: %s; pedindo para entrar", uid)
    if urls:
        PENDING[uid] = m
        if len(PENDING) > 5000: PENDING.pop(next(iter(PENDING)))
    ask_join(m); return False

def host_of(url):
    return re.sub(r"^www\.|^m\.|^mobile\.|^web\.", "", urlparse(url).netloc.lower().split("@")[-1].split(":")[0])

def detect(url):
    if urlparse(url).scheme not in ("http", "https"): return None
    h = host_of(url)
    for site, (_, rx) in SITES.items():
        if re.search(rx, h): return site
    return None

def is_safe_url(url):
    # Bloqueia endereços internos (SSRF): só aceita http(s) para IPs públicos.
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname: return False
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except Exception:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global: return False
    return bool(infos)

def safe_get(url, max_redirects=8, **kw):
    # requests.get que valida cada redirecionamento antes de segui-lo.
    for _ in range(max_redirects + 1):
        if not is_safe_url(url): raise FetchError("Endereço bloqueado por segurança.")
        r = requests.get(url, allow_redirects=False, **kw)
        if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
            loc = r.headers.get("location")
            r.close()
            if not loc: break
            url = urljoin(url, loc); continue
        return r
    raise FetchError("Redirecionamentos demais nesse link.")

def resolve_short(url):
    if host_of(url) in SHORT_HOSTS:
        try:
            with safe_get(url, headers={"User-Agent": UA}, timeout=20, stream=True) as r:
                return r.url
        except Exception as e:
            logger.warning("falha ao resolver link curto de %s: %s", host_of(url), type(e).__name__)
    return url

def clean_for_log(url):
    p = urlparse(url)
    return f"{p.netloc}{p.path}"[:120]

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
    return ["--impersonate", "chrome"] if site == "facebook" else ["--user-agent", UA]

def ytdlp_base(site, d):
    cmd = [YTDLP, "--no-warnings", "--no-progress", "-o", f"{d}/{OUT_TMPL}"] + ytdlp_http_args(site)
    if site == "youtube": cmd += YT_ARGS
    c = cookie_for(site)
    if c: cmd += ["--cookies", c]
    return cmd

def download_instagram_photos(directory):
    # O yt-dlp identifica fotos do Instagram pelos metadados, sem formatos de vídeo.
    extensions = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
    for path in sorted(glob.glob(os.path.join(directory, "*.info.json"))):
        partial = path + ".part"
        try:
            with open(path, encoding="utf-8") as source:
                info = json.load(source)
            if (info.get("extractor_key") != "Instagram" or info.get("_type") == "playlist"
                    or info.get("formats") != [] or info.get("duration") is not None
                    or info.get("_has_drm")):
                continue
            url = info.get("thumbnail") or ""
            host = urlparse(url).hostname or ""
            if not host.endswith((".cdninstagram.com", ".fbcdn.net")):
                continue
            with safe_get(url, headers={"User-Agent": UA, "Referer": "https://www.instagram.com/"},
                          stream=True, timeout=20) as response:
                response.raise_for_status()
                mime = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                extension = extensions.get(mime)
                if extension is None:
                    continue
                size = 0
                with open(partial, "wb") as target:
                    for chunk in response.iter_content(65536):
                        size += len(chunk)
                        if size > PHOTO_LIMIT:
                            break
                        target.write(chunk)
                if 0 < size <= PHOTO_LIMIT:
                    os.replace(partial, path[:-len(".info.json")] + extension)
        except (OSError, ValueError, requests.RequestException, FetchError) as error:
            logger.info("foto do Instagram indisponível: %s", type(error).__name__)
        finally:
            if os.path.isfile(partial):
                os.remove(partial)


def run_ytdlp(site, url, d):
    instagram_post = site == "instagram" and urlparse(url).path.startswith("/p/")
    output = "%(autonumber)05d_%(id).60B.%(ext)s" if instagram_post else OUT_TMPL
    cmd = [YTDLP, "--no-warnings", "--no-progress", "-o", f"{d}/{output}",
           "--merge-output-format", "mp4", "--write-info-json", "--no-playlist"] + ytdlp_http_args(site)
    if site == "youtube":
        cmd += YT_ARGS + ["-S", "res:1080,fps,vcodec:h264,acodec:m4a",
                "-f", "bv*[filesize<42M][format_id!$=-sr]+ba[abr<=160]/bv*[filesize_approx<42M][format_id!$=-sr]+ba[abr<=160]"
                      "/b[filesize<49M]/bv*[height<=720][format_id!$=-sr]+ba[abr<=160]/bv*+ba/b"]
    else:
        cmd += ["-f", "bv*+ba/b", "-S", "vcodec:h264,res"]
    c = cookie_for(site)
    if c: cmd += ["--cookies", c]
    if instagram_post:
        cmd += ["--ignore-no-formats-error"]
    r = subprocess.run(cmd + [url], capture_output=True, text=True, timeout=1200)
    if instagram_post:
        download_instagram_photos(d)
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
        response = safe_get(url, headers={"User-Agent": UA}, timeout=20)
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

def send_post_caption(chat_id, caption, reply_to, prefix="📝 Texto da publicação:\n"):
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
    with safe_get(url, headers={"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9"}, timeout=30) as resp:
        h = resp.text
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
            with safe_get(v, headers={"User-Agent": UA, "Referer": "https://www.kwai.com/"}, stream=True, timeout=60) as r:
                r.raise_for_status()
                with open(out, "wb") as fh:
                    for chunk in r.iter_content(1 << 16): fh.write(chunk)
            if os.path.getsize(out) > 10000: return
        except Exception as e:
            logger.warning("kwai: falha em %s: %s", clean_for_log(v), type(e).__name__)
    raise FetchError("Achei o vídeo do Kwai, mas o download falhou.")

INSTAGRAM_LOGIN_RX = re.compile(
    r"redirected to (?:the )?login page|login required|requires? (?:a )?log(?:in|ged.in)|"
    r"only available for registered users|restricted video|private (?:account|post)", re.I)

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
    logger.warning("falha %s: %s", clean_for_log(url), log[-1500:])
    shutil.rmtree(d, ignore_errors=True)
    if site == "instagram":
        path = urlparse(url).path
        if path.startswith(("/stories/", "/s/")) and not cookie_for(site):
            raise FetchError("Para acessar esse Story ou destaque, o bot precisa de uma sessão do Instagram configurada.", log)
        if INSTAGRAM_LOGIN_RX.search(log):
            raise FetchError("O Instagram restringiu o acesso a esse link. Confira se a publicação está pública e tente novamente.", log)
        raise FetchError("Não consegui baixar a mídia desse link do Instagram. Confira se a publicação ainda está disponível.", log)
    if site == "facebook" and re.search(r"No video found|404 Not Found", log):
        raise FetchError("Não encontrei vídeo nesse link do Facebook. Ele pode ter sido apagado, ser privado "
                         "ou só aparecer para quem está logado.", log)
    if site == "facebook" and re.search(r"facebook\.com/login|log ?in (?:required|to)|sign in|use --cookies", log, re.I):
        raise FetchError("O Facebook redirecionou o link para a tela de login. Não consegui acessar esse vídeo pelo bot.", log)
    if cookie_for(site) is None and re.search(r"log ?in (?:required|to)|sign in|requires? (?:login|auth)|age.restrict|use --cookies", log, re.I):
        raise FetchError(f"O {SITES[site][0]} pediu login para esse conteúdo. Ele pode ser privado ou restrito por idade.", log)
    raise FetchError("Não consegui baixar. O link pode não ter mídia, ser privado ou ter sido removido.", log)

def probe(path, input_options=()):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                              "format=duration,format_name:stream=codec_type,codec_name,pix_fmt,width,height",
                              "-of", "json", *input_options, path], capture_output=True, text=True, timeout=60).stdout
        data = json.loads(out or "{}")
    except Exception:
        return {}
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s for s in streams if s.get("codec_type") == "audio"), {})
    try: dur = float(data.get("format", {}).get("duration") or 0)
    except ValueError: dur = 0
    return {"vcodec": v.get("codec_name"), "pix_fmt": v.get("pix_fmt"), "width": v.get("width") or 0,
            "height": v.get("height") or 0, "acodec": a.get("codec_name"), "duration": dur,
            "format": data.get("format", {}).get("format_name", "")}

def ios_compatible(info, path):
    # O app Fotos do iPhone aceita com segurança: MP4, H.264 4:2:0 de 8 bits, áudio AAC (ou sem áudio).
    return (path.lower().endswith(".mp4") and "mp4" in info.get("format", "")
            and info.get("vcodec") == "h264" and info.get("pix_fmt") in ("yuv420p", "yuvj420p")
            and info.get("acodec") in (None, "aac")
            and info.get("width", 0) % 2 == 0 and info.get("height", 0) % 2 == 0)

def _encode(path, out, max_h, kbps=None):
    vf = f"scale=-2:'trunc(min({max_h},ih)/2)*2',format=yuv420p"
    rate = ["-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.3)}k", "-bufsize", f"{kbps * 2}k"] if kbps else ["-crf", "23"]
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", path, "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf,
           "-c:v", "libx264", "-profile:v", "high", "-level:v", "4.1", "-preset", "veryfast", *rate,
           "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-ar", "44100", "-movflags", "+faststart", out]
    subprocess.run(cmd, capture_output=True, timeout=1800)
    return out if os.path.exists(out) and os.path.getsize(out) > 0 else None

def normalize_video(path):
    """Devolve um MP4 compatível com iPhone e abaixo do limite do Telegram, ou None."""
    info = probe(path)
    base = path.rsplit(".", 1)[0]
    size = os.path.getsize(path)
    if info and ios_compatible(info, path) and size <= LIMIT:
        out = base + "_ios.mp4"
        # Só reorganiza o arquivo (moov no início), sem perda de qualidade.
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", path, "-map", "0", "-c", "copy",
                            "-movflags", "+faststart", out], capture_output=True, timeout=300)
        return out if r.returncode == 0 and os.path.exists(out) else path
    out = base + "_ios.mp4"
    if size <= LIMIT:
        res = _encode(path, out, 1080)
        if res and os.path.getsize(res) <= LIMIT: return res
    dur = info.get("duration") or 0
    if not dur: return None
    for max_h in (720, 480):
        kbps = int((44 * 8 * 1024) / dur) - 128
        if kbps < 120: return None
        res = _encode(path, out, max_h, kbps)
        if res and os.path.getsize(res) <= LIMIT: return res
    return None

def shrink(path):
    # Mantido por compatibilidade: agora a compressão também normaliza para iPhone.
    return normalize_video(path)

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
                notify("📦 O vídeo passa de 50 MB, o limite que o Telegram permite para bots. "
                       "Estou comprimindo para caber, então a qualidade pode cair um pouco...")
            s = normalize_video(f)
            if not s:
                warns.append("⚠️ Este vídeo é longo demais: mesmo comprimido, passa de 50 MB, o limite que o Telegram "
                             "permite para bots. Não consigo enviá-lo por aqui.")
                continue
            items.append(("video", s))
        elif size <= LIMIT:
            items.append(("doc", f))
        else:
            warns.append("⚠️ Um dos arquivos passa de 50 MB, o limite que o Telegram permite para bots, e não pôde ser enviado.")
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
            logger.warning("falha ao enviar %s: %s", desc, e)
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

def prune_audio_cache(reserve=0):
    """Chamado com AUDIO_LOCK adquirido."""
    now = time.time()
    entries = []
    total = 0
    for entry in os.scandir(AUDIO_DIR):
        if not entry.is_dir(follow_symlinks=False):
            continue
        created = entry.stat().st_mtime
        if entry.name.startswith("work-"):
            if now - created >= 2 * 3600:
                shutil.rmtree(entry.path, ignore_errors=True)
            continue
        if now - created >= AUDIO_TTL:
            shutil.rmtree(entry.path, ignore_errors=True)
            continue
        size = sum(f.stat().st_size for f in os.scandir(entry.path) if f.is_file())
        entries.append((created, entry.path, size))
        total += size
    for _, directory, size in sorted(entries):
        if total + reserve <= AUDIO_CACHE_LIMIT:
            break
        shutil.rmtree(directory)
        total -= size


def audio_cache_loop():
    while True:
        try:
            with AUDIO_LOCK:
                prune_audio_cache()
        except OSError:
            logger.exception("falha na limpeza do cache de áudio")
        time.sleep(60)


def offer_audio(chat_id, items, reply_to):
    token = uuid.uuid4().hex
    directory = os.path.join(AUDIO_DIR, f"{chat_id}_{token}")
    try:
        videos = [path for kind, path in items if kind == "video" and probe(path).get("acodec")]
        size = sum(os.path.getsize(path) for path in videos)
        if not videos or size > AUDIO_CACHE_LIMIT:
            return
        with AUDIO_LOCK:
            prune_audio_cache(reserve=size)
            os.mkdir(directory)
            for index, path in enumerate(videos, 1):
                os.link(path, os.path.join(directory, f"{index:03d}.mp4"))
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🎵 Baixar áudio", callback_data=f"audio:{token}"))
        bot.send_message(chat_id, "🎵 Áudio em MP3 disponível por até 30 minutos.", reply_markup=markup,
                         reply_to_message_id=reply_to, allow_sending_without_reply=True)
    except Exception as error:
        with AUDIO_LOCK:
            shutil.rmtree(directory, ignore_errors=True)
        logger.warning("opção de áudio indisponível: %s", type(error).__name__)


def encode_audio(video, output, input_options=()):
    duration = probe(video, input_options).get("duration", 0)
    bitrate = min(128, int((LIMIT - 1024 * 1024) * 8 / (duration * 1000))) if duration > 0 else 128
    if bitrate < 32:
        return False
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-v", "error", *input_options, "-i", video, "-map", "0:a:0", "-vn",
         "-map_metadata", "-1", "-c:a", "libmp3lame", "-b:a", f"{bitrate}k", output],
        capture_output=True, timeout=300)
    return result.returncode == 0 and os.path.isfile(output) and 0 < os.path.getsize(output) <= LIMIT


@bot.callback_query_handler(func=lambda c: bool(re.fullmatch(r"audio:[a-f0-9]{32}", c.data or "")))
def audio_callback(c):
    if not c.message:
        bot.answer_callback_query(c.id, "Áudio indisponível.", show_alert=True)
        return
    chat_id = c.message.chat.id
    directory = os.path.join(AUDIO_DIR, f"{chat_id}_{c.data[6:]}")
    with AUDIO_LOCK:
        already_active = directory in AUDIO_ACTIVE
        AUDIO_ACTIVE.add(directory)
    if already_active:
        bot.answer_callback_query(c.id, "Este áudio já está sendo preparado.")
        return
    acquired = JOBS.acquire(blocking=False)
    try:
        if not acquired:
            bot.answer_callback_query(c.id, "O bot está ocupado. Tente de novo em instantes.")
            return
        with TemporaryDirectory(prefix="work-", dir=AUDIO_DIR) as work:
            videos = []
            with AUDIO_LOCK:
                if os.path.isdir(directory) and time.time() - os.path.getmtime(directory) < AUDIO_TTL:
                    for path in sorted(glob.glob(os.path.join(directory, "*.mp4"))):
                        saved = os.path.join(work, os.path.basename(path))
                        os.link(path, saved)
                        videos.append(saved)
            if not videos:
                bot.answer_callback_query(c.id, "Áudio expirado. Reenvie o link para gerar outra opção.", show_alert=True)
                return
            bot.answer_callback_query(c.id, "Preparando o áudio em MP3…")
            failed = 0
            for index, video in enumerate(videos, 1):
                output = os.path.join(work, "audio.mp3" if len(videos) == 1 else f"audio-{index}.mp3")
                try:
                    if not encode_audio(video, output):
                        failed += 1
                        continue
                    def send(output=output):
                        with open(output, "rb") as audio:
                            return bot.send_audio(chat_id, audio, timeout=300, reply_to_message_id=c.message.message_id,
                                                  allow_sending_without_reply=True)
                    retry(send, os.path.basename(output))
                except Exception as error:
                    failed += 1
                    logger.warning("falha ao gerar ou enviar MP3: %s", type(error).__name__)
                finally:
                    if os.path.isfile(output):
                        os.remove(output)
            if failed:
                bot.send_message(chat_id, f"⚠️ Não consegui gerar ou enviar {failed} áudio(s).",
                                 reply_to_message_id=c.message.message_id, allow_sending_without_reply=True)
    finally:
        if acquired:
            JOBS.release()
        with AUDIO_LOCK:
            AUDIO_ACTIVE.discard(directory)


@bot.message_handler(commands=["meuid"])
def meuid(m):
    bot.reply_to(m, f"Seu ID no Telegram é {m.from_user.id}")

HELP = ("Olá! No privado, envie um vídeo de até 20 MB e receba o áudio em MP3 e a transcrição da fala. Pode enviar como arquivo também.\n\nMe mande um link que eu baixo na melhor qualidade e te envio aqui:\n"
        "• Instagram: reels, vídeos, fotos, carrosséis, stories e destaques\n"
        "• X (Twitter): vídeos e fotos\n• YouTube: vídeos\n• Pinterest: fotos e vídeos\n"
        "• TikTok: vídeos\n• Kwai: vídeos\n• Facebook: vídeos\n\nQuando houver texto na publicação, envio junto com a mídia. Se o vídeo tiver legenda disponível, também envio o arquivo de legenda.\nPara receber só o áudio em MP3, use o botão Baixar áudio após o envio do vídeo.\nO acesso a stories e destaques depende de uma sessão do Instagram configurada no bot.\n\n"
        "📦 O Telegram só permite que bots enviem arquivos de até 50 MB. Vídeos maiores são comprimidos automaticamente "
        "(a qualidade pode cair um pouco). Vídeos muito longos, como lives inteiras, podem não caber nem comprimidos.")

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
        set_channel(chat, invite=args[1] if len(args) > 1 else None, by_owner=True)
        bot.reply_to(m, f"✅ Canal obrigatório: {chat.title}")
    except Exception as e:
        bot.reply_to(m, f"Não consegui acessar esse canal: {e}")

@bot.my_chat_member_handler()
def added(u):
    if u.chat.type == "channel" and u.new_chat_member.status == "administrator":
        set_channel(u.chat)

VOICE_RELAY = os.environ.get("VOICE_RELAY", "").strip().rstrip("/")
if VOICE_RELAY and not re.fullmatch(r"https://flaviometro-voz\.[a-zA-Z0-9-]+\.workers\.dev", VOICE_RELAY):
    raise ValueError("Endereço do Worker de voz inválido")

AUDIO_APP_URL = "https://assumcaonerd.github.io/flaviometro-bot/"

def audio_app_keyboard():
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🎵 Áudio e texto no celular", web_app=WebAppInfo(url=AUDIO_APP_URL)))
    return markup


def offer_local_audio(m, oversized=False):
    intro = ("O Telegram só permite que eu baixe até 20 MB. "
             "Para extrair só o áudio, selecione o vídeo novamente na galeria.\n\n" if oversized else "")
    bot.reply_to(m, intro + "Toque no botão para extrair o áudio de um vídeo ou transcrever uma gravação em português. "
                 "Tudo é processado no celular. Se precisar, abra no navegador\n"
                 + AUDIO_APP_URL, reply_markup=audio_app_keyboard(), disable_web_page_preview=True)


@bot.message_handler(commands=["audio"])
def local_audio(m):
    if m.chat.type == "private" and authorized(m):
        offer_local_audio(m)


@bot.message_handler(commands=["start", "help"])
def start(m):
    if not authorized(m): return
    if m.chat.type == "private":
        voice_help = ("🎙️ Áudios e mensagens de voz de até 20 MB enviados no privado são "
                      "transcritos automaticamente pela Cloudflare, conforme a cota gratuita.\n\n"
                      if VOICE_RELAY else "")
        bot.reply_to(m, voice_help + "🎵 Para extrair áudio ou transcrever no celular, use /audio "
                     "ou o botão abaixo.\n\n" + HELP, reply_markup=audio_app_keyboard())
    else:
        bot.reply_to(m, HELP)

def notify_owner(text):
    if not OWNER_ID: return
    try: bot.send_message(OWNER_ID, text, parse_mode=None, disable_web_page_preview=True)
    except Exception as e: logger.warning("aviso ao dono falhou: %s", type(e).__name__)

def record(site, ok, detail=""):
    alert = None
    with STATS_LOCK:
        STATS["ok" if ok else "fail"][site] = STATS["ok" if ok else "fail"].get(site, 0) + 1
        if ok:
            STATS["streak"][site] = 0
        else:
            STATS["last_error"][site] = (time.strftime("%d/%m %H:%M"), detail[-300:])
            STATS["streak"][site] = STATS["streak"].get(site, 0) + 1
            if STATS["streak"][site] == ALERT_AFTER: alert = STATS["streak"][site]
    if alert:
        notify_owner(f"⚠️ Flaviômetro: {SITES[site][0]} falhou {alert} vezes seguidas.\n"
                     f"Último erro: {detail[-300:] or 'sem detalhe'}\nUse /status para ver o resumo.")

ALERT_AFTER = int(os.environ.get("ALERT_AFTER", "3"))

def process_url(chat_id, reply_to, url, site):
    """Baixa e entrega uma publicação. Devolve (sucesso, resumo)."""
    msg = bot.send_message(chat_id, f"⏳ Baixando {describe(site, url)}...", reply_to_message_id=reply_to,
                           allow_sending_without_reply=True)
    def notify(t):
        try: bot.edit_message_text(t, chat_id, msg.message_id)
        except Exception: pass
    if not JOBS.acquire(blocking=False):
        notify("⏳ Muitos pedidos ao mesmo tempo. Seu link está na fila e já será baixado...")
        JOBS.acquire()
        notify(f"⏳ Baixando {describe(site, url)}...")
    files = []
    try:
        site, files, subs = fetch_with_subs(url, include_subs=False)
        notify(f"📤 Preparando e enviando {len(files)} arquivo(s)...")
        items, warns = prepare(files, notify)
        if items:
            send_items(chat_id, items, reply_to)
            offer_audio(chat_id, items, reply_to)
        got_caption = False
        if items:
            notify("🔎 Buscando o texto da publicação...")
            try:
                post_caption = fetch_post_caption(site, url, job_directory(files))
                if post_caption:
                    send_post_caption(chat_id, post_caption, reply_to); got_caption = True
                else: logger.info("texto da publicação indisponível (%s)", site)
            except Exception as e: logger.warning("texto da publicação não enviado: %s", type(e).__name__)
            if any(f.lower().endswith(VIDEO_EXT) for f in files):
                notify("📝 Verificando legendas do vídeo...")
                try: subs = fetch_subs(site, url, job_directory(files))
                except Exception as e: logger.warning("legendas indisponíveis: %s", type(e).__name__)
        for lang, f in subs:
            try:
                def sub(f=f, lang=lang):
                    with open(f, "rb") as fh:
                        return bot.send_document(chat_id, fh, caption=f"📝 Legenda ({lang})", timeout=120,
                                                 reply_to_message_id=reply_to, allow_sending_without_reply=True)
                retry(sub, os.path.basename(f))
            except Exception as e: logger.warning("legenda não enviada: %s", type(e).__name__)
        for w in warns: bot.send_message(chat_id, w)
        try: bot.delete_message(chat_id, msg.message_id)
        except Exception: pass
        ok = bool(items)
        record(site, ok, "" if ok else "; ".join(warns))
        kinds = sorted({k for k, _ in items})
        return ok, f"{len(items)} item(ns) {'/'.join(kinds)}, texto {'sim' if got_caption else 'não'}, legendas {len(subs)}"
    except FetchError as e:
        notify(f"❌ {e}")
        record(site, False, getattr(e, "detail", "") or str(e))
        return False, str(e)
    except Exception as e:
        logger.exception("erro ao processar %s", clean_for_log(url))
        notify("❌ Erro ao processar o link. Tente de novo em instantes.")
        record(site, False, f"{type(e).__name__}: {str(e)[:200]}")
        return False, f"{type(e).__name__}: {str(e)[:200]}"
    finally:
        JOBS.release()
        if files:
            job_dir = job_directory(files)
            if job_dir: shutil.rmtree(job_dir, ignore_errors=True)

UPLOAD_LIMIT = 20 * 1024 * 1024
SPEECH_LOCK = threading.Lock()
SPEECH_DIR = os.environ.get("WHISPER_DIR", "/opt/whisper")
# Apenas contêineres de vídeo locais. Não abrir playlists ou URLs de uploads.
UPLOAD_OPTIONS = ["-protocol_whitelist", "file", "-format_whitelist",
                  "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,flv,mpeg,mpegts"]


def transcribe(audio):
    prefix = audio + ".transcript"
    with SPEECH_LOCK:
        subprocess.run([
            "whisper-cli", "-m", os.path.join(SPEECH_DIR, "model.bin"),
            "--vad", "-vm", os.path.join(SPEECH_DIR, "vad.bin"),
            "-l", os.environ.get("WHISPER_LANGUAGE", "pt"), "-t", "2", "-f", audio, "-otxt", "-of", prefix,
        ], check=True, timeout=900, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(prefix + ".txt", encoding="utf-8") as result:
        return " ".join(result.read().split())


def private_video(m):
    if m.chat.type != "private":
        return False
    if m.content_type in ("video", "video_note"):
        return True
    doc = m.document
    return ((doc.mime_type or "").lower().startswith("video/") or
            (doc.file_name or "").lower().endswith(VIDEO_EXT + (".avi", ".3gp", ".ts")))


@bot.message_handler(func=private_video, content_types=["video", "video_note", "document"])
def handle_upload(m):
    if not authorized(m):
        return
    media = getattr(m, m.content_type)
    if (media.file_size or 0) > UPLOAD_LIMIT:
        offer_local_audio(m, oversized=True)
        return
    bot.reply_to(m, "Recebi o vídeo. Vou extrair o MP3 e transcrever a fala. Isso pode levar alguns minutos.")
    try:
        with JOBS, TemporaryDirectory(prefix="upload-") as work:
            remote = bot.get_file(media.file_id)
            if (remote.file_size or 0) > UPLOAD_LIMIT:
                offer_local_audio(m, oversized=True)
                return
            video = os.path.join(work, "video")
            audio = os.path.join(work, "audio.mp3")
            with open(video, "wb") as target:
                target.write(bot.download_file(remote.file_path))
            info = probe(video, UPLOAD_OPTIONS)
            if not info.get("vcodec"):
                bot.reply_to(m, "Não consegui ler o vídeo. Tente enviar em MP4.")
                return
            if not info.get("acodec"):
                bot.reply_to(m, "Esse vídeo não tem faixa de áudio para extrair ou transcrever.")
                return
            if not encode_audio(video, audio, input_options=UPLOAD_OPTIONS):
                bot.reply_to(m, "Não consegui extrair o áudio. Tente enviar um trecho menor em MP4.")
                return

            def send_mp3():
                with open(audio, "rb") as stream:
                    return bot.send_audio(m.chat.id, stream, timeout=300,
                                          reply_to_message_id=m.message_id, allow_sending_without_reply=True)
            try:
                retry(send_mp3, "MP3 do vídeo")
            except Exception:
                bot.reply_to(m, "Não consegui enviar o MP3. Vou tentar a transcrição.")
            try:
                text = transcribe(audio)
                if text:
                    send_post_caption(m.chat.id, text, m.message_id, prefix="📝 Transcrição do vídeo\n")
                else:
                    bot.reply_to(m, "Não identifiquei fala no áudio.")
            except Exception:
                logger.exception("Falha na transcrição do vídeo")
                bot.reply_to(m, "Não consegui concluir a transcrição. Tente novamente com um trecho menor.")
    except Exception as exc:
        logger.exception("Falha no processamento do vídeo")
        if "file is too big" in str(exc).lower():
            offer_local_audio(m, oversized=True)
        else:
            bot.reply_to(m, "Não consegui processar o vídeo. Tente reenviar em MP4.")


@bot.channel_post_handler(func=lambda m: (register_channel(m.chat), set_channel(m.chat), False)[-1] if not (m.text or m.caption) else True, content_types=["text","photo","video","document","audio","animation","voice","video_note","sticker","poll","location","contact"])
@bot.message_handler(func=lambda m: bool(m.text or m.caption) and not (m.text or "").startswith("/"), content_types=["text","photo","video","document","audio","animation","voice","video_note","sticker","poll","location","contact"])
def handle(m):
    if not authorized(m): return
    public = m.chat.type != "private"
    text = m.text or m.caption or ""
    urls = list(dict.fromkeys(URL_RE.findall(text)))[:5]
    resolved = [(u, detect(resolve_short(u))) for u in urls]
    if public:
        resolved = [(u, s) for u, s in resolved if s]
        if not resolved: return
    if not resolved:
        bot.reply_to(m, "Não encontrei nenhum link na sua mensagem. Mande um link do Instagram, X, YouTube, Pinterest, TikTok, Kwai ou Facebook.")
        return
    for url, site in resolved:
        if not site:
            bot.reply_to(m, "Esse link não é de um site suportado.\nSuporto Instagram, X, YouTube, Pinterest, TikTok, Kwai e Facebook.")
            continue
        logger.info("pedido [%s %s] de %s: %s (%s)", m.chat.type, m.chat.id,
                    m.from_user.id if m.from_user else "-", clean_for_log(url), site)
        process_url(m.chat.id, m.message_id, url, site)

VERSION = (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "local")[:7]

def tool_version(cmd):
    try: return subprocess.run([cmd, "--version"], capture_output=True, text=True, timeout=20).stdout.strip().splitlines()[0]
    except Exception: return "?"

@bot.message_handler(commands=["status"])
def status(m):
    if m.chat.type != "private" or not m.from_user or not is_owner(m.from_user.id): return
    up = int(time.time() - STARTED)
    lines = [f"🤖 Flaviômetro Bot, versão {VERSION}",
             f"No ar há {up // 3600}h{(up % 3600) // 60:02d}min",
             f"Último contato com o Telegram: há {int(time.time() - LAST_POLL[0])}s",
             f"Downloads em andamento: {MAX_JOBS - JOBS._value}/{MAX_JOBS}",
             f"yt-dlp {tool_version(YTDLP)} | gallery-dl {tool_version(GALLERYDL)}",
             f"Dados persistentes em {BASE}", ""]
    with STATS_LOCK:
        for site, (name, _) in SITES.items():
            ok, fail = STATS["ok"].get(site, 0), STATS["fail"].get(site, 0)
            if ok or fail:
                line = f"{name}: {ok} ok, {fail} falha(s)"
                if site in STATS["last_error"] and STATS["streak"].get(site):
                    line += f" (última falha {STATS['last_error'][site][0]})"
                lines.append(line)
    if len(lines) == 7: lines.append("Nenhum download desde o último reinício.")
    bot.reply_to(m, "\n".join(lines), parse_mode=None)

def selftest_urls():
    data = _repo_json("selftest_urls.json", {})
    env = os.environ.get("SELFTEST_URLS", "")
    if env: data.update(json.loads(env))
    return {k: v for k, v in data.items() if isinstance(v, str) and v.startswith("http")}

@bot.message_handler(commands=["teste"])
def teste(m):
    # Teste real de ponta a ponta: baixa e entrega no Telegram um link de cada plataforma.
    if m.chat.type != "private" or not m.from_user or not is_owner(m.from_user.id): return
    args = (m.text or "").split()[1:]
    targets = {detect(resolve_short(a)) or a: a for a in args} if args else selftest_urls()
    if not targets:
        bot.reply_to(m, "Nenhum link de teste configurado. Use /teste <link1> <link2> ..."); return
    bot.reply_to(m, f"🧪 Iniciando teste real com {len(targets)} link(s)...")
    run_selftest(m.chat.id, targets, m.message_id)

def run_selftest(chat_id, targets, reply_to=None):
    report, passed = [], 0
    for name, url in targets.items():
        site = detect(resolve_short(url))
        if not site:
            report.append(f"❌ {name}: link não reconhecido"); continue
        t0 = time.time()
        ok, detail = process_url(chat_id, reply_to, url, site)
        passed += ok
        line = f"{'✅' if ok else '❌'} {SITES[site][0]} ({int(time.time() - t0)}s): {detail[:200]}"
        logger.info("selftest %s", line)
        report.append(line)
    summary = f"🧪 Resultado do teste ({passed}/{len(targets)}):\n" + "\n".join(report)
    logger.info("selftest concluído: %s/%s", passed, len(targets))
    try: bot.send_message(chat_id, summary, parse_mode=None)
    except Exception as e: logger.warning("resumo do teste não enviado: %s", type(e).__name__)
    return passed, len(targets)

def selftest_scheduler():
    # Teste automático: após cada deploy (SELFTEST_ON_START=1) e a cada SELFTEST_EVERY_HOURS horas.
    # O resultado é entregue na conversa do dono e registrado no log.
    every = float(os.environ.get("SELFTEST_EVERY_HOURS", "0") or 0)
    on_start = os.environ.get("SELFTEST_ON_START", "") == "1"
    if not OWNER_ID or not (on_start or every): return
    def loop():
        for _ in range(60):
            if TG_OK[0]: break
            time.sleep(5)
        if on_start:
            try: run_selftest(OWNER_ID, selftest_urls())
            except Exception: logger.exception("selftest falhou")
        while every:
            time.sleep(every * 3600)
            try: run_selftest(OWNER_ID, selftest_urls())
            except Exception: logger.exception("selftest falhou")
    threading.Thread(target=loop, daemon=True, name="selftest").start()

LAST_POLL = [time.time()]
TG_OK = [False]
_orig_get_updates = apihelper.get_updates
def _get_updates_hb(*a, **k):
    r = _orig_get_updates(*a, **k)
    LAST_POLL[0] = time.time()
    return r
apihelper.get_updates = _get_updates_hb

def watchdog():
    # Só reinicia se a chamada ao Telegram travar de fato (não retornar nem com erro).
    def loop():
        while True:
            time.sleep(10)
            idle = time.time() - LAST_POLL[0]
            if idle > 120:
                logger.error("polling travado há %ss, reiniciando o processo", int(idle))
                os._exit(1)
    threading.Thread(target=loop, daemon=True, name="watchdog").start()

def health_server():
    # Endpoint /health para o healthcheck do Railway: 200 só quando o Telegram responde.
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            healthy = TG_OK[0] and time.time() - LAST_POLL[0] < 90
            body = json.dumps({"ok": healthy, "version": VERSION,
                               "last_poll_s": int(time.time() - LAST_POLL[0])}).encode()
            self.send_response(200 if healthy else 503)
            self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    port = int(os.environ.get("PORT", "8080"))
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", port), H)
        threading.Thread(target=srv.serve_forever, daemon=True, name="health").start()
        logger.info("healthcheck em :%s/health", port)
    except OSError as e:
        logger.warning("healthcheck indisponível: %s", e)

def startup_checks():
    # Valida o token e remove webhook antigo (webhook ativo impede o long polling).
    while True:
        try:
            me = bot.get_me()
            logger.info("Token válido: @%s", me.username)
            break
        except Exception as e:
            code = getattr(e, "error_code", None)
            if code == 401:
                logger.critical("TELEGRAM_BOT_TOKEN inválido ou revogado (401). Gere um novo no @BotFather.")
                LAST_POLL[0] = time.time(); time.sleep(300); continue
            logger.warning("Telegram indisponível no início: %s", e)
            LAST_POLL[0] = time.time(); time.sleep(10)
    try:
        info = bot.get_webhook_info()
        if getattr(info, "url", ""):
            logger.warning("webhook ativo encontrado; removendo para usar long polling")
            bot.delete_webhook(drop_pending_updates=False)
    except Exception as e:
        logger.warning("não consegui verificar webhook: %s", type(e).__name__)
    if not OWNER_ID: logger.error("OWNER_ID não configurado: conversas privadas ficarão bloqueadas.")
    for tool in ("ffmpeg", "ffprobe", "bun"):
        if not shutil.which(tool): logger.error("ferramenta ausente no ambiente: %s", tool)
    logger.info("yt-dlp %s, gallery-dl %s", tool_version(YTDLP), tool_version(GALLERYDL))

def announce_start():
    # Avisa o dono quando o bot volta ao ar (no máximo uma vez a cada 30 min).
    stamp = os.path.join(BASE, "last_start")
    try: last = os.path.getmtime(stamp)
    except OSError: last = 0
    if time.time() - last > 1800:
        notify_owner(f"✅ Flaviômetro Bot no ar (versão {VERSION}).")
    try:
        with open(stamp, "w") as fh: fh.write(str(time.time()))
    except OSError: pass

def relay_poll(offset):
    # Substitui a consulta periódica ao Telegram. Nenhum arquivo é enviado
    # ao Worker pelo bot. A chave HMAC nunca é incluída na requisição.
    acl = load_acl()
    payload = json.dumps(dict(time=int(time.time()), offset=offset,
                              owner=acl["owner"], allowed=acl["allowed"],
                              channel=load_chan().get("id")), separators=(",", ":")).encode()
    signature = hmac.digest(TOKEN.encode(), b"flaviometro-poll-v1:" + payload, "sha256").hex()
    response = requests.post(VOICE_RELAY + "/poll", data=payload, timeout=(5, 50),
                             headers={"X-Signature": signature}, allow_redirects=False)
    response.raise_for_status()
    expected = hmac.digest(TOKEN.encode(), b"flaviometro-result-v1:" + signature.encode() +
                           b":" + response.content, "sha256").hex()
    if not hmac.compare_digest(expected, response.headers.get("X-Signature", "")):
        raise ValueError("Resposta do Worker inválida")
    body = response.json()
    return [telebot.types.Update.de_json(u) for u in body["updates"]], body["next"]


def poll_forever():
    offset = None
    conflicts = 0
    relay_retry = 0
    relay_online = False
    while True:
        try:
            via_worker = VOICE_RELAY and time.monotonic() >= relay_retry
            if via_worker:
                try:
                    ups, offset = relay_poll(offset)
                    if not relay_online:
                        logger.info("Cloudflare autenticada e conectada ao Telegram")
                        relay_online = True
                except Exception as error:
                    relay_online = False
                    status = getattr(getattr(error, "response", None), "status_code", None)
                    if status == 409:
                        # A instância anterior pode estar encerrando a consulta durante o deploy.
                        conflicts += 1
                        if conflicts <= 3:
                            logger.warning("409 no Worker de voz, nova tentativa em 5 segundos")
                            time.sleep(5)
                            continue
                    relay_retry = time.monotonic() + 300
                    logger.warning("Worker indisponível (%s). Retomando polling direto.", status or type(error).__name__)
                    continue
            else:
                ups = bot.get_updates(offset=offset, timeout=20, long_polling_timeout=20,
                                      allowed_updates=["message", "channel_post", "callback_query", "my_chat_member"])
            LAST_POLL[0] = time.time()
            if not TG_OK[0]:
                logger.info("Telegram conectado; polling ativo")
            TG_OK[0] = True; conflicts = 0
        except Exception as e:
            LAST_POLL[0] = time.time()
            code = getattr(e, "error_code", None)
            if code == 409:
                # Outra instância usando o mesmo token (ou troca de deploy em andamento).
                conflicts += 1
                TG_OK[0] = True
                if conflicts in (1, 30): logger.warning("409: outra instância está usando este token")
                time.sleep(5); continue
            if code == 401:
                TG_OK[0] = False
                logger.critical("token inválido (401) durante o polling"); time.sleep(60); continue
            TG_OK[0] = False
            logger.warning("getUpdates falhou: %s", type(e).__name__); time.sleep(3); continue
        if ups:
            if not via_worker:
                offset = ups[-1].update_id + 1
            try: bot.process_new_updates(ups)
            except Exception: logger.exception("falha ao despachar updates")

if __name__ == "__main__":
    logger.info("Bot iniciando; versão %s", VERSION)
    health_server()
    watchdog()
    startup_checks()
    announce_start()
    selftest_scheduler()
    threading.Thread(target=audio_cache_loop, daemon=True, name="audio-cache").start()
    while True:
        try:
            poll_forever()
        except Exception:
            logger.exception("polling caiu, reiniciando")
            time.sleep(5)

