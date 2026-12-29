"""Svpn — движок: настройки, подписки, конфиги Xray и sing-box.

Как устроено:
    sing-box (перехватчик) — ловит трафик выбранных программ и сайтов
        через виртуальную сетевую карту и отдаёт его в Xray.
        Всё остальное идёт напрямую, мимо VPN.
    Xray (VPN) — держит связь с серверами подписок, сам выбирает
        живой узел, а капризные к региону сайты ведёт отдельным
        «европейским» контуром.

Порты Xray (для программ, которые настраиваются вручную):
    127.0.0.1:10877  HTTP-прокси   (Гермес, мост Проявки)
    127.0.0.1:10878  SOCKS5        (Телеграм)
    127.0.0.1:10882  SOCKS5 «быстрый» — сюда перехватчик шлёт Телеграм:
                     только серверы с хорошей скоростью скачивания
    0.0.0.0:10880    HTTP для айпада (пускает только домашнюю сеть и Tailscale)

Модуль не зависит от Windows: всё, что про процессы и реестр, — в app.py.
"""
import base64
import copy
import json
import os
import re
import urllib.parse
import urllib.request

HTTP_PORT = 10877
SOCKS_PORT = 10878
IPAD_PORT = 10880
FAST_PORT = 10882
UI_PORT = 10870
IPAD_PAC_PORT = 10881
PROBE_URL = "https://www.gstatic.com/generate_204"
SPEED_URL = "https://speed.cloudflare.com/__down?bytes=4000000"   # замер скорости серверов

# Свои сети никогда не идут через туннель.
PRIVATE_NETS = [
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
    "169.254.0.0/16", "100.64.0.0/10", "224.0.0.0/4", "255.255.255.255/32",
    "fc00::/7", "fe80::/10", "ff00::/8",
]

# Программы, которые качают тяжёлые файлы: их ведём только через серверы
# с хорошей скоростью (по замерам), а не через тот, что быстрее ответил.
FAST_APPS = ["telegram.exe"]
SLOW_MBPS = 5          # сервер медленнее этого — не годится ни для чего тяжёлого

# Программы, которым перехват не нужен никогда: сам туннель и Tailscale.
ALWAYS_DIRECT_APPS = [
    "xray.exe", "sing-box.exe", "tailscaled.exe", "tailscale-ipn.exe",
    "tailscale.exe",
]

# Узлы, по названию которых видно, что выход российский или мобильный:
# для «европейского» контура они не годятся.
RU_MARKERS = ("росси", "russia", "\U0001F1F7\U0001F1FA", "wi-fi only",
              "wifi only")
MOBILE_MARKERS = ("4g", "lte", "антизаглушк", "белый список")

SUPPORTED = ("vless", "vmess", "trojan", "shadowsocks", "hysteria")


# ---------------------------------------------------------------- настройки

def default_sites():
    """Готовый список сайтов. geo=True — только через европейский выход."""
    S = lambda name, domains, on=True, geo=False, note="": {
        "name": name, "domains": domains, "on": on, "geo": geo, "note": note}
    return [
        S("Adobe и Creative Cloud",
          ["adobe.com", "adobe.io", "adobelogin.com", "adobelogin.net",
           "adobesc.com", "adobestatic.com", "adobeoobe.com", "adobess.com",
           "adobecc.com", "adobe.net", "adobedc.net", "adobedtm.com",
           "adobeprojectm.com", "creativecloud.com", "acrobat.com",
           "typekit.net", "typekit.com", "behance.net"],
          note="Firefly, генеративная заливка, шрифты"),
        S("Google и Gemini", ["generativelanguage.googleapis.com"], geo=True,
          note="API Gemini для плагинов — только европейский выход"),
        S("Google: Доки, Диск, почта",
          ["google.com", "google.ru", "googleapis.com", "gstatic.com",
           "googleusercontent.com", "gvt1.com", "gvt2.com"]),
        S("YouTube",
          ["youtube.com", "youtu.be", "youtube-nocookie.com",
           "googlevideo.com", "ytimg.com", "ggpht.com"]),
        S("Gemini в браузере", list(GEMINI_WEB_DOMAINS), geo=True,
          note="сайт Gemini и AI Studio — только через серверы, которые Gemini пускает"),
        S("Claude", ["claude.ai", "claude.com", "anthropic.com",
                     "claudeusercontent.com"], geo=True),
        S("ChatGPT и Sora",
          ["chatgpt.com", "openai.com", "oaiusercontent.com", "oaistatic.com",
           "sora.com"], geo=True,
          note="картинки и файлы идут с oaiusercontent.com"),
        S("Leonardo", ["leonardo.ai"], geo=True,
          note="весь сайт, включая картинки с cdn.leonardo.ai"),
        S("OpenRouter", ["openrouter.ai"], geo=True),
        S("Magnific и Freepik",
          ["magnific.ai", "magnific.com", "freepik.com", "freepiklabs.com",
           "cdnpk.net"], geo=True),
        S("Higgsfield",
          ["higgsfield.ai", "d8j0ntlcm91z4.cloudfront.net",
           "d2ol7oe51mr4n9.cloudfront.net", "dqv0cqkoy5oj7.cloudfront.net"]),
        S("Telegram в браузере",
          ["telegram.org", "t.me", "telegram.me", "telesco.pe",
           "cdn-telegram.org"],
          note="web.telegram.org; программе Telegram хватает пункта в «Программах»"),
        S("Плагины AlkaidVision и AI Lab",
          ["alkaidvision.com", "alkaidart.com", "picture-instruments.com"]),
        S("fal.ai", ["fal.run", "fal.ai", "fal.media"]),
        S("Hugging Face", ["huggingface.co", "hf.co", "hf.space"]),
        S("Instagram, WhatsApp, Facebook",
          ["instagram.com", "cdninstagram.com", "ig.me",
           "whatsapp.com", "whatsapp.net", "wa.me",
           "facebook.com", "facebook.net", "fbcdn.net", "fbsbx.com", "fb.com",
           "fb.me", "messenger.com", "threads.net", "threads.com"],
          note="сайты и веб-версии Meta"),
        S("Tailscale", ["tailscale.com", "tailscale.io"]),
        S("Проверка выхода", ["api.country.is", "ifconfig.co"], geo=True,
          note="служебное: показывает страну выхода"),
    ]


def default_apps():
    A = lambda name, exe=(), paths=(), on=True, note="": {
        "name": name, "exe": list(exe), "paths": list(paths), "on": on,
        "note": note}
    return [
        A("Photoshop", ["Photoshop.exe"],
          note="весь трафик Фотошопа, включая плагины"),
        A("Creative Cloud",
          ["Creative Cloud.exe", "Adobe Desktop Service.exe",
           "CCXProcess.exe", "CCLibrary.exe", "CoreSync.exe",
           "AdobeIPCBroker.exe", "Adobe Crash Processor.exe"]),
        A("Telegram", ["Telegram.exe"],
          note="лечит медленную отправку файлов"),
        A("Google Chrome", ["chrome.exe"], on=False,
          note="весь браузер целиком; обычно хватает списка сайтов"),
    ]


def default_settings():
    return {
        "version": 1,
        "enabled": True,
        "autostart": True,
        "subscriptions": {"main": [], "geo": []},
        "sites": default_sites(),
        "apps": default_apps(),
        "ipad": False,
        "theme": "night",
        "glass": True,
        # Сервер, выбранный вручную: ключ (node_key) и имя. Пусто — «Авто».
        "server": "",
        "server_name": "",
        # Готовые пункты списка, которые пользователь уже видел: новые пункты
        # из обновлений добавляются один раз, удалённые — не возвращаются.
        "known_sites": [x["name"] for x in default_sites()],
    }


# Пункты, которые были в списке до 1.1.6 — у старых настроек «знакомыми» считаем их.
SITES_BEFORE_116 = [
    "Adobe и Creative Cloud", "Google и Gemini", "Google: Доки, Диск, почта",
    "YouTube", "Claude", "OpenRouter", "Magnific и Freepik", "Higgsfield",
    "Плагины AlkaidVision и AI Lab", "fal.ai", "Hugging Face", "Tailscale",
    "Проверка выхода",
]


def add_new_default_sites(s, known):
    """Добавить в список готовые пункты, появившиеся в новой версии."""
    known = list(known)
    have = {x.get("name") for x in s["sites"]}
    pos = max(0, len(s["sites"]) - 1)  # перед «Проверкой выхода», если она последняя
    if not s["sites"] or s["sites"][-1].get("name") != "Проверка выхода":
        pos = len(s["sites"])
    for site in default_sites():
        if site["name"] in known:
            continue
        known.append(site["name"])
        if site["name"] not in have:
            s["sites"].insert(pos, site)
            pos += 1
    s["known_sites"] = known


def load_settings(path):
    s = default_settings()
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        s.update({k: v for k, v in saved.items() if k in s})
        add_new_default_sites(s, saved.get("known_sites", SITES_BEFORE_116))
    except (OSError, ValueError):
        pass
    return s


def save_settings(path, s):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def clean_domain(d):
    """Привести «https://www.Site.com/path», «*.site.com» к «site.com»."""
    d = (d or "").strip().lower()
    d = re.sub(r"^[a-z]+://", "", d).split("/")[0].split(":")[0]
    d = d.lstrip("*.").strip(".")
    if d.startswith("www."):
        d = d[4:]
    return d if re.fullmatch(r"[a-z0-9.\-]+\.[a-z0-9\-]+", d) else ""


# Общие хостинги: у них поддомен — это отдельный сайт, обрезать нельзя.
SHARED_HOSTS = (
    "cloudfront.net", "amazonaws.com", "googleapis.com", "appspot.com",
    "web.app", "firebaseapp.com", "github.io", "githubusercontent.com",
    "vercel.app", "netlify.app", "pages.dev", "workers.dev", "herokuapp.com",
    "azurewebsites.net", "blob.core.windows.net", "hf.space", "blogspot.com",
    "r2.dev", "onrender.com", "fly.dev", "replit.app", "gradio.live",
)
# Двойные зоны: у них «сайт» — три последних части (bbc.co.uk).
TWO_PART_ZONES = (
    "co.uk", "org.uk", "ac.uk", "com.au", "co.jp", "co.kr", "com.br",
    "com.cn", "com.tr", "com.ua", "com.ru", "msk.ru", "spb.ru", "co.in",
)


def site_domain(d):
    """«app.leonardo.ai» → «leonardo.ai»: тогда в туннель попадут и картинки
    с cdn.leonardo.ai. На общих хостингах (*.cloudfront.net) адрес не трогаем."""
    d = clean_domain(d)
    if not d:
        return ""
    if any(d.endswith("." + h) for h in SHARED_HOSTS):
        return d
    parts = d.split(".")
    keep = 3 if ".".join(parts[-2:]) in TWO_PART_ZONES else 2
    return ".".join(parts[-keep:])


def preset_for(domain):
    """Готовый пункт списка, к которому относится адрес (chatgpt.com → «ChatGPT и Sora»)."""
    for site in default_sites():
        if any(domain == x or domain.endswith("." + x) for x in site["domains"]):
            return site
    return None


def active_domains(s, geo=None):
    out = []
    for site in s.get("sites", []):
        if not site.get("on"):
            continue
        if geo is not None and bool(site.get("geo")) != geo:
            continue
        for d in site.get("domains", []):
            d = clean_domain(d)
            if d and d not in out:
                out.append(d)
    return out


def active_apps(s):
    names, paths = [], []
    for a in s.get("apps", []):
        if not a.get("on"):
            continue
        for e in a.get("exe", []):
            if e and e not in names:
                names.append(e)
        for p in a.get("paths", []):
            if p and p not in paths:
                paths.append(p)
    return names, paths


# ---------------------------------------------------------------- подписки

def fetch_url(url, proxy=None, timeout=30):
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler(
            {"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": "v2rayNG/1.8.0"})
    with opener.open(req, timeout=timeout) as r:
        return r.read()


def parse_subscription(raw):
    """Подписка → список (название, outbound Xray).

    Понимает оба формата, которые отдают провайдеры:
      * JSON — массив готовых конфигов Xray (как у GoVPN и Iron Curtain);
      * текст или base64 — ссылки vless:// vmess:// trojan:// ss:// hy2://.
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="ignore")
    raw = raw.strip()
    out = []
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if isinstance(data, dict):
        data = [data]
    if isinstance(data, list):
        for i, cfg in enumerate(data):
            if not isinstance(cfg, dict):
                continue
            for ob in cfg.get("outbounds", []):
                if ob.get("tag") == "proxy" and ob.get("protocol") in SUPPORTED:
                    ob = copy.deepcopy(ob)
                    ob.pop("tag", None)
                    out.append((str(cfg.get("remarks") or f"узел {i + 1}"), ob))
        return out
    text = raw
    if "://" not in text:
        try:
            text = base64.b64decode(text + "=" * (-len(text) % 4)).decode(
                "utf-8", errors="ignore")
        except Exception:
            return []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = parse_link(line)
        except Exception:
            r = None
        if r:
            out.append(r)
    return out


def _q(qs, k, d=""):
    v = qs.get(k)
    return v[0] if v else d


def _stream(net, sec, qs, host_default):
    """Собрать streamSettings Xray из параметров ссылки."""
    net = net or "tcp"
    st = {"network": net}
    if net == "ws":
        st["wsSettings"] = {"path": _q(qs, "path", "/"),
                            "headers": {"Host": _q(qs, "host")} if _q(qs, "host") else {}}
    elif net == "grpc":
        st["grpcSettings"] = {"serviceName": _q(qs, "serviceName"),
                              "multiMode": _q(qs, "mode") == "multi"}
    elif net in ("xhttp", "splithttp"):
        st["network"] = "xhttp"
        st["xhttpSettings"] = {"path": _q(qs, "path", "/"),
                               "host": _q(qs, "host"),
                               "mode": _q(qs, "mode", "auto")}
    elif net in ("httpupgrade",):
        st["httpupgradeSettings"] = {"path": _q(qs, "path", "/"),
                                     "host": _q(qs, "host")}
    if sec == "reality":
        st["security"] = "reality"
        st["realitySettings"] = {
            "serverName": _q(qs, "sni"), "publicKey": _q(qs, "pbk"),
            "shortId": _q(qs, "sid"), "fingerprint": _q(qs, "fp", "chrome"),
            "spiderX": _q(qs, "spx")}
    elif sec == "tls":
        st["security"] = "tls"
        tls = {"serverName": _q(qs, "sni", host_default),
               "fingerprint": _q(qs, "fp", "chrome")}
        if _q(qs, "alpn"):
            tls["alpn"] = _q(qs, "alpn").split(",")
        if _q(qs, "allowInsecure") in ("1", "true"):
            tls["allowInsecure"] = True
        st["tlsSettings"] = tls
    else:
        st["security"] = "none"
    return st


def parse_link(link):
    u = urllib.parse.urlsplit(link)
    name = urllib.parse.unquote(u.fragment) or u.hostname or "узел"
    qs = urllib.parse.parse_qs(u.query)
    scheme = u.scheme.lower()
    if scheme == "vless":
        user = {"id": urllib.parse.unquote(u.username or ""),
                "encryption": _q(qs, "encryption", "none"),
                "flow": _q(qs, "flow")}
        ob = {"protocol": "vless",
              "settings": {"vnext": [{"address": u.hostname, "port": u.port or 443,
                                      "users": [user]}]},
              "streamSettings": _stream(_q(qs, "type", "tcp"),
                                        _q(qs, "security", "none"), qs, u.hostname)}
        return name, ob
    if scheme == "trojan":
        ob = {"protocol": "trojan",
              "settings": {"servers": [{"address": u.hostname, "port": u.port or 443,
                                        "password": urllib.parse.unquote(u.username or "")}]},
              "streamSettings": _stream(_q(qs, "type", "tcp"),
                                        _q(qs, "security", "tls"), qs, u.hostname)}
        return name, ob
    if scheme == "vmess":
        body = link[len("vmess://"):].split("#")[0]
        j = json.loads(base64.b64decode(body + "=" * (-len(body) % 4)))
        q = {"path": [j.get("path", "")], "host": [j.get("host", "")],
             "sni": [j.get("sni", "") or j.get("host", "")],
             "fp": [j.get("fp", "chrome")], "alpn": [j.get("alpn", "")],
             "serviceName": [j.get("path", "")]}
        ob = {"protocol": "vmess",
              "settings": {"vnext": [{"address": j["add"], "port": int(j["port"]),
                                      "users": [{"id": j["id"],
                                                 "alterId": int(j.get("aid", 0)),
                                                 "security": j.get("scy", "auto")}]}]},
              "streamSettings": _stream(j.get("net", "tcp"),
                                        "tls" if j.get("tls") == "tls" else "none",
                                        q, j["add"])}
        return j.get("ps") or name, ob
    if scheme == "ss":
        userinfo = urllib.parse.unquote(u.username or "")
        if ":" not in userinfo:
            userinfo = base64.urlsafe_b64decode(
                userinfo + "=" * (-len(userinfo) % 4)).decode()
        method, password = userinfo.split(":", 1)
        ob = {"protocol": "shadowsocks",
              "settings": {"servers": [{"address": u.hostname, "port": u.port,
                                        "method": method, "password": password}]}}
        return name, ob
    if scheme in ("hy2", "hysteria2"):
        tls = {"serverName": _q(qs, "sni", u.hostname), "alpn": ["h3"]}
        if _q(qs, "insecure") in ("1", "true"):
            tls["allowInsecure"] = True
        ob = {"protocol": "hysteria",
              "settings": {"address": u.hostname, "port": u.port or 443, "version": 2},
              "streamSettings": {"network": "hysteria",
                                 "hysteriaSettings": {"version": 2,
                                                      "auth": urllib.parse.unquote(u.username or "")},
                                 "security": "tls", "tlsSettings": tls}}
        return name, ob
    return None


def is_ru(name):
    low = name.lower()
    return any(m.lower() in low for m in RU_MARKERS)


def is_mobile(name):
    low = name.lower()
    return any(m in low for m in MOBILE_MARKERS)


# ---------------------------------------------------------------- Xray

TEST_PORT_BASE = 10900   # 127.0.0.1:10900+N — отдельный вход на каждый сервер для проверок
MAX_NODES = 60

# Что проверяем на каждом сервере. strict=True — сервис капризен к стране:
# сервер, не прошедший такую проверку, не попадёт в «европейский» контур.
# Сайт Gemini сам решает, из какой страны человек, и бывает строже, чем
# API: выход может открывать API, а сайт пишет «не поддерживается в вашей
# стране». Поэтому сайт проверяем отдельно и пускаем только через
# серверы, которые прошли эту проверку.
GEMINI_WEB_DOMAINS = ["gemini.google.com", "gemini.google", "aistudio.google.com",
                      "alkalimakersuite-pa.clients6.google.com"]
GEMINI_WEB_OK = "45631641,null,true"   # метка в странице, когда Gemini доступен
# Страны, где сайт Gemini не работает (коды, как их пишет сама страница)
GEMINI_WEB_BLOCKED = {"RUS", "BLR", "CHN", "HKG", "MAC", "IRN", "PRK", "CUB", "SYR"}

SERVICE_CHECKS = [
    {"id": "gemini", "name": "Gemini", "strict": True,
     "url": "https://generativelanguage.googleapis.com/v1beta/models?key=check"},
    {"id": "claude", "name": "Claude", "strict": True,
     "url": "https://api.anthropic.com/v1/models"},
    {"id": "openrouter", "name": "OpenRouter", "strict": True,
     "url": "https://openrouter.ai/api/v1/models"},
    {"id": "gemini_web", "name": "Gemini (сайт)", "strict": False, "full": True,
     "url": "https://gemini.google.com/"},
]


def node_key(ob):
    """Устойчивый ключ сервера: не зависит от порядка в подписке."""
    import hashlib
    o = {k: v for k, v in ob.items() if k != "tag"}
    return hashlib.sha1(json.dumps(o, sort_keys=True).encode()).hexdigest()[:12]


def node_tag(i):
    """Имя сервера внутри Xray. Всегда две цифры: Xray ищет серверы по началу
    имени, и «n1» захватил бы заодно n10, n11…"""
    return f"n{i:02d}"


def find_pinned(s, nodes):
    """Номер сервера, выбранного вручную, или None («Авто» или его больше нет).

    Провайдер может поменять у сервера ключи — тогда узнаём его по имени,
    если такое имя в подписке одно."""
    key, name = s.get("server"), s.get("server_name")
    if not key:
        return None
    nodes = nodes[:MAX_NODES]
    for i, (_, ob) in enumerate(nodes):
        if node_key(ob) == key:
            return i
    same = [i for i, (n, _) in enumerate(nodes) if name and n == name]
    return same[0] if len(same) == 1 else None


def service_verdict(sid, status, body):
    """Пропускает ли сервис этот выход. status — HTTP-код, body — начало ответа."""
    low = (body or "").lower()
    if sid == "gemini":
        # без ключа нормальный ответ — 400 «API key not valid»;
        # из неподдерживаемой страны — «User location is not supported»
        return status in (200, 400, 401, 403) and "location" not in low
    if sid == "claude":
        # без ключа нормальный ответ — 401; из запретной страны — 403
        return status in (200, 401, 404, 405)
    if sid == "gemini_web":
        # Главное — какую страну видит сайт: метка доступности у Google меняется
        if status != 200:
            return False
        cc = gemini_web_country(body)
        if cc:
            return cc not in GEMINI_WEB_BLOCKED
        return GEMINI_WEB_OK in (body or "")
    if sid == "openrouter":
        # бывает 403 «Access denied by security policy» на части выходов
        return status == 200
    return 200 <= status < 500


def pick_nodes(nodes, checks):
    """Разложить серверы по контурам.

    checks — результаты проверок {node_key: {...}}. Если проверок ещё не было,
    выбираем по названию: без российских и мобильных узлов.
    Возвращает (основной контур, европейский контур) — списки индексов.
    """
    main, geo = [], []
    for i, (name, ob) in enumerate(nodes):
        c = checks.get(node_key(ob)) if checks else None
        if c is not None:
            if not c.get("alive"):
                continue
            main.append(i)
            if c.get("strict_ok"):
                geo.append(i)
        else:
            if not is_mobile(name):
                main.append(i)
            if not is_ru(name) and not is_mobile(name):
                geo.append(i)
    if not main:
        main = [i for i in range(len(nodes))]
    return main, geo


def gemini_web_country(body):
    """Какую страну видит сайт Gemini (трёхбуквенный код) — для журнала."""
    import re
    m = re.search(r',2,1,200,"([A-Z]{3})"', body or "")
    return m.group(1) if m else ""


def pick_gemini_web(nodes, checks):
    """Серверы, через которые сайт Gemini открывается."""
    out = []
    for i, (_, ob) in enumerate(nodes):
        c = (checks or {}).get(node_key(ob)) or {}
        if c.get("alive") and (c.get("services") or {}).get("gemini_web"):
            out.append(i)
    return out


# Сайты, которым нельзя менять выход посреди работы: YouTube выдаёт ссылку на
# поток под конкретный адрес, и если поток пойдёт через другой сервер — отказ
# («нет подключения» при переключении трека). Их держим на одном сервере.
STICKY_DOMAINS = ["youtube.com", "youtu.be", "youtube-nocookie.com",
                  "googlevideo.com", "ytimg.com", "ggpht.com", "youtubei.googleapis.com"]


def sticky_domains(s):
    """Домены «одного сервера», если такой сайт включён в списке."""
    act = active_domains(s, geo=False)
    return [d for d in STICKY_DOMAINS if d in act or
            (d == "youtubei.googleapis.com" and "youtube.com" in act)]


def pick_sticky(nodes, checks, current=None, avoid=()):
    """Один сервер для «капризных» сайтов: текущий, пока он жив, иначе самый
    быстрый живой, по возможности не российский. Возвращает индекс или None."""
    nodes = nodes[:MAX_NODES]
    main_i, _ = pick_nodes(nodes, checks)
    ok = [i for i in main_i if node_key(nodes[i][1]) not in avoid]
    if not ok:
        return None
    for i in ok:
        if node_key(nodes[i][1]) == current:
            return i

    def score(i):
        c = (checks or {}).get(node_key(nodes[i][1])) or {}
        ru = c.get("country") == "RU" or is_ru(nodes[i][0])
        return (ru, c.get("ping") or 99999, i)
    return min(ok, key=score)


def speed_groups(nodes, speeds, now=None, max_age=6 * 3600):
    """По замерам скорости: (медленные, быстрые) — множества индексов серверов.

    speeds — {node_key: [[Мбит/с или 0, когда], ...]} — последние замеры.
    Сервер медленный, если по последним замерам (не меньше двух) у него
    обычно меньше SLOW_MBPS. Быстрые — те, у кого обычно не меньше половины
    скорости лучшего. Пока замеров мало — оба множества пустые.
    """
    import time as _t
    now = now or _t.time()
    med = {}
    for i, (_, ob) in enumerate(nodes[:MAX_NODES]):
        hist = [v for v, at in (speeds or {}).get(node_key(ob)) or []
                if now - at < max_age]
        if len(hist) >= 2:
            hs = sorted(hist)
            med[i] = hs[(len(hs) - 1) // 2]        # «обычная» скорость, с запасом вниз
    if not med:
        return set(), set()
    slow = {i for i, v in med.items() if v < SLOW_MBPS}
    best = max(med.values())
    fast = {i for i, v in med.items() if v >= max(SLOW_MBPS, best / 2)}
    return slow, fast


def build_xray(s, nodes, enabled=True, log_path=None, checks=None, sticky=None,
               avoid=(), slow=(), fast=(), pinned=None):
    """nodes — список (название, outbound) из всех подписок.

    enabled=False: Xray остаётся на тех же портах, но всё пускает напрямую,
    чтобы вручную настроенные программы (Гермес, Телеграм) не отвалились,
    когда Svpn выключен.

    pinned — номер сервера, выбранного вручную: всё идёт через него, а пока он
    не отвечает — по обычным правилам «Авто».
    """
    nodes = nodes[:MAX_NODES]
    cfg = {
        "log": {"loglevel": "warning"},
        "dns": {"servers": ["1.1.1.1", "8.8.8.8"], "queryStrategy": "UseIP"},
        "inbounds": [
            {"tag": "http-in", "port": HTTP_PORT, "listen": "127.0.0.1",
             "protocol": "http", "settings": {"allowTransparent": False},
             "sniffing": {"enabled": True, "destOverride": ["http", "tls", "quic"]}},
            {"tag": "socks-in", "port": SOCKS_PORT, "listen": "127.0.0.1",
             "protocol": "socks", "settings": {"udp": True, "auth": "noauth"},
             "sniffing": {"enabled": True, "destOverride": ["http", "tls", "quic"]}},
            {"tag": "fast-in", "port": FAST_PORT, "listen": "127.0.0.1",
             "protocol": "socks", "settings": {"udp": True, "auth": "noauth"},
             "sniffing": {"enabled": True, "destOverride": ["http", "tls", "quic"]}},
        ],
        "outbounds": [],
        "routing": {"domainStrategy": "AsIs", "balancers": [], "rules": []},
    }
    if log_path:
        cfg["log"]["error"] = log_path
    if s.get("ipad"):
        cfg["inbounds"].append(
            {"tag": "ipad-in", "port": IPAD_PORT, "listen": "0.0.0.0",
             "protocol": "http", "settings": {"allowTransparent": False},
             "sniffing": {"enabled": True, "destOverride": ["http", "tls"]}})
    rules = cfg["routing"]["rules"]
    # Айпад пускаем только из домашней сети и Tailscale.
    rules.append({"type": "field", "inboundTag": ["ipad-in"],
                  "source": ["geoip:!private"], "outboundTag": "block"})

    if not enabled or not nodes:
        cfg["outbounds"] = [{"tag": "direct", "protocol": "freedom"},
                            {"tag": "block", "protocol": "blackhole"}]
        rules.append({"type": "field", "network": "tcp,udp", "outboundTag": "direct"})
        return cfg

    obs = []
    for i, (name, ob) in enumerate(nodes):
        ob = copy.deepcopy(ob)
        ob["tag"] = node_tag(i)
        obs.append(ob)
        # отдельный вход на каждый сервер — для проверок в окне «Серверы»
        cfg["inbounds"].append({"tag": f"t{i}", "port": TEST_PORT_BASE + i,
                                "listen": "127.0.0.1", "protocol": "http",
                                "settings": {"allowTransparent": False}})
        rules.append({"type": "field", "inboundTag": [f"t{i}"], "outboundTag": node_tag(i)})
    rules.append({"type": "field", "ip": ["geoip:private"], "outboundTag": "direct"})
    cfg["outbounds"] = obs + [{"tag": "direct", "protocol": "freedom"},
                              {"tag": "block", "protocol": "blackhole"}]

    main_i, geo_i = pick_nodes(nodes, checks)
    # Серверы, на которых недавно зависла связь, временно не берём
    # (если без них никого не остаётся — берём всех).
    if avoid:
        main_i = [i for i in main_i if i not in avoid] or main_i
        geo_i = [i for i in geo_i if i not in avoid] or geo_i
    # Медленные по замерам серверы тоже не берём: у них может быть хороший
    # отклик, и «самый быстро отвечающий» выбирает их, а качают они по капле.
    if slow:
        main_i = [i for i in main_i if i not in slow] or main_i
        geo_i = [i for i in geo_i if i not in slow] or geo_i
    # Для тяжёлых программ (Телеграм) — только серверы с хорошей скоростью.
    fast_i = [i for i in main_i if i in set(fast or ())] or main_i
    main_sel = [node_tag(i) for i in main_i]
    geo_sel = [node_tag(i) for i in geo_i]
    fast_sel = [node_tag(i) for i in fast_i]
    cfg["observatory"] = {"subjectSelector": sorted(set(main_sel + geo_sel + fast_sel)),
                          "probeURL": PROBE_URL, "probeInterval": "30s",
                          "enableConcurrency": True}
    cfg["routing"]["balancers"].append(
        {"tag": "auto", "selector": main_sel, "strategy": {"type": "leastPing"}})
    cfg["routing"]["balancers"].append(
        {"tag": "fast", "selector": fast_sel, "strategy": {"type": "leastPing"}})
    st_domains = sticky_domains(s)
    fast_in = ["fast-in"]
    if pinned is not None and 0 <= pinned < len(nodes):
        # Всё — через выбранный сервер. Xray сам раз в 30 секунд проверяет, жив ли
        # он; если нет, соединение по «петле» (loopback) возвращается в правила
        # ниже, то есть идёт как в «Авто». Ожил — всё само вернётся на него.
        pin_tag = node_tag(pinned)
        if st_domains:
            rules.append({"type": "field", "network": "udp", "port": "443",
                          "domain": ["domain:" + d for d in st_domains],
                          "outboundTag": "block"})
        for bal, inbound, lost in (("pin", ["http-in", "socks-in", "ipad-in"], "lost"),
                                   ("pin-fast", ["fast-in"], "lost-fast")):
            cfg["outbounds"].append({"tag": "to-" + lost, "protocol": "loopback",
                                     "settings": {"inboundTag": lost}})
            cfg["routing"]["balancers"].append(
                {"tag": bal, "selector": [pin_tag], "fallbackTag": "to-" + lost,
                 "strategy": {"type": "leastPing"}})
            rules.append({"type": "field", "inboundTag": inbound, "balancerTag": bal})
        cfg["observatory"]["subjectSelector"] = sorted(
            set(cfg["observatory"]["subjectSelector"]) | {pin_tag})
        # Пока Xray после запуска ещё никого не проверил, он берёт первый в списке.
        cfg["outbounds"].sort(key=lambda o: o["tag"] != pin_tag)
        fast_in.append("lost-fast")
    rules.append({"type": "field", "inboundTag": fast_in, "balancerTag": "fast"})
    if sticky is not None and 0 <= sticky < len(nodes) and st_domains:
        doms = ["domain:" + d for d in st_domains]
        # быстрый способ связи (QUIC) многие серверы не пропускают — сразу
        # отказываем, чтобы плеер не ждал, а шёл обычным путём
        rules.append({"type": "field", "network": "udp", "port": "443",
                      "domain": doms, "outboundTag": "block"})
        rules.append({"type": "field", "domain": doms, "outboundTag": node_tag(sticky)})
    gw_domains = [d for d in active_domains(s) if d in GEMINI_WEB_DOMAINS]
    gw_i = [i for i in pick_gemini_web(nodes, checks) if i not in avoid] \
        or pick_gemini_web(nodes, checks)
    gw_i = [i for i in gw_i if i not in set(slow or ())] or gw_i
    if gw_domains and gw_i:
        cfg["routing"]["balancers"].append(
            {"tag": "gweb", "selector": [node_tag(i) for i in gw_i],
             "strategy": {"type": "leastPing"}})
        cfg["observatory"]["subjectSelector"] = sorted(
            set(cfg["observatory"]["subjectSelector"]) | {node_tag(i) for i in gw_i})
        rules.append({"type": "field",
                      "domain": ["domain:" + d for d in gw_domains],
                      "balancerTag": "gweb"})
    geo_domains = active_domains(s, geo=True)
    if geo_sel and geo_domains:
        cfg["routing"]["balancers"].append(
            {"tag": "geo", "selector": geo_sel, "strategy": {"type": "leastPing"}})
        rules.append({"type": "field",
                      "domain": ["domain:" + d for d in geo_domains],
                      "balancerTag": "geo"})
    rules.append({"type": "field", "network": "tcp,udp", "balancerTag": "auto"})
    return cfg


# ---------------------------------------------------------------- sing-box

def build_singbox(s, log_path=None):
    """Перехватчик: выбранные программы и сайты → Xray, остальное напрямую."""
    names, paths = active_apps(s)
    domains = active_domains(s)
    rules = [
        # DNS не перехватываем: Windows спрашивает имена как обычно, а
        # сайт узнаём по самому соединению (имя в TLS/QUIC).
        {"action": "sniff"},
        {"process_name": ALWAYS_DIRECT_APPS, "outbound": "direct"},
        {"ip_is_private": True, "outbound": "direct"},
        {"ip_cidr": ["100.64.0.0/10"], "outbound": "direct"},
    ]
    fast = [n for n in names if n.lower() in FAST_APPS]
    names = [n for n in names if n.lower() not in FAST_APPS]
    if fast:
        rules.append({"process_name": fast, "outbound": "vpn-fast"})
    if names:
        rules.append({"process_name": names, "outbound": "vpn"})
    if paths:
        rules.append({"process_path": paths, "outbound": "vpn"})
    if domains:
        rules.append({"domain_suffix": domains, "outbound": "vpn"})
    cfg = {
        "log": {"level": "error", "timestamp": True},
        "dns": {
            "servers": [{"type": "local", "tag": "local"}],
            "final": "local",
            "strategy": "prefer_ipv4",
        },
        "inbounds": [{
            "type": "tun", "tag": "tun-in", "interface_name": "Svpn",
            # Только IPv4: у большинства домашних провайдеров IPv6 нет, и с ним
            # программы сперва стучатся в пустоту (так было у неё 19.10).
            "address": ["172.19.0.1/30"],
            "mtu": 9000, "auto_route": True, "strict_route": False,
            "stack": "mixed",
            "route_exclude_address": PRIVATE_NETS,
        }],
        "outbounds": [
            {"type": "direct", "tag": "direct"},
            {"type": "socks", "tag": "vpn", "server": "127.0.0.1",
             "server_port": SOCKS_PORT, "version": "5"},
            {"type": "socks", "tag": "vpn-fast", "server": "127.0.0.1",
             "server_port": FAST_PORT, "version": "5"},
        ],
        "route": {
            "rules": rules,
            "final": "direct",
            "auto_detect_interface": True,
            "default_domain_resolver": "local",
        },
    }
    if log_path:
        cfg["log"]["output"] = log_path
    return cfg


# ---------------------------------------------------------------- айпад

def build_ipad_pac(s, proxy_host):
    """Файл правил для айпада: сайты из списка — через туннель компа."""
    doms = active_domains(s)
    lst = ",\n        ".join(json.dumps(d) for d in doms)
    return f"""// Svpn: правила для айпада. Создано автоматически.
function FindProxyForURL(url, host) {{
    var TUNNEL = "PROXY {proxy_host}:{IPAD_PORT}";
    host = host.toLowerCase();
    if (isPlainHostName(host) || /^(10|127|192\\.168|172\\.(1[6-9]|2\\d|3[01]))\\./.test(host)
        || /^100\\.(6[4-9]|[7-9]\\d|1[01]\\d|12[0-7])\\./.test(host)
        || dnsDomainIs(host, ".local") || dnsDomainIs(host, ".ts.net")) {{
        return "DIRECT";
    }}
    var list = [
        {lst}
    ];
    for (var i = 0; i < list.length; i++) {{
        if (host === list[i] || dnsDomainIs(host, "." + list[i])) return TUNNEL;
    }}
    return "DIRECT";
}}
"""


# ---------------------------------------------------------------- айфон и айпад

# Профиль для приложения sing-box на айфоне/айпаде. Там нельзя ловить трафик
# по программам, поэтому вместо «Программ» — сайты и адреса серверов.
PHONE_FILE_NAME = "svpn-phone.json"

# App Store и загрузки приложений (без VPN у неё не работают).
PHONE_APPLE = ["apple.com", "mzstatic.com", "itunes.com", "cdn-apple.com",
               "aaplimg.com", "apple-cloudkit.com"]

# Телеграм ходит к своим серверам по цифровым адресам, а не по именам сайтов.
TELEGRAM_DOMAINS = ["telegram.org", "telegram.me", "t.me", "telegra.ph",
                    "telesco.pe", "cdn-telegram.org", "tdesktop.com", "graph.org"]
TELEGRAM_IPS = [
    "91.108.4.0/22", "91.108.8.0/22", "91.108.12.0/22", "91.108.16.0/22",
    "91.108.20.0/22", "91.108.56.0/22", "91.105.192.0/23", "149.154.160.0/20",
    "185.76.151.0/24", "95.161.64.0/20",
    "2001:b28:f23c::/48", "2001:b28:f23d::/48", "2001:b28:f23f::/48",
    "2001:67c:4e8::/48", "2a0a:f280::/32",
]

UTLS_FP = ("chrome", "firefox", "edge", "safari", "360", "qq", "ios",
           "android", "random", "randomized")


def _sb_tls(st):
    """streamSettings Xray → блок tls sing-box (или None без шифрования)."""
    sec = st.get("security", "none")
    if sec == "reality":
        r = st.get("realitySettings", {})
        fp = r.get("fingerprint") or "chrome"
        return {"enabled": True, "server_name": r.get("serverName", ""),
                "utls": {"enabled": True,
                         "fingerprint": fp if fp in UTLS_FP else "chrome"},
                "reality": {"enabled": True,
                            "public_key": r.get("publicKey") or r.get("password", ""),
                            "short_id": r.get("shortId", "")}}
    if sec == "tls":
        t = st.get("tlsSettings", {})
        out = {"enabled": True}
        if t.get("serverName"):
            out["server_name"] = t["serverName"]
        if t.get("alpn"):
            out["alpn"] = t["alpn"]
        if t.get("allowInsecure"):
            out["insecure"] = True
        fp = t.get("fingerprint")
        if fp:
            out["utls"] = {"enabled": True,
                           "fingerprint": fp if fp in UTLS_FP else "chrome"}
        return out
    return None


def _sb_transport(st):
    """Транспорт sing-box. False — такой транспорт sing-box не умеет."""
    net = st.get("network", "tcp")
    if net in ("tcp", "raw"):
        hdr = (st.get("tcpSettings") or st.get("rawSettings") or {}).get("header", {})
        return None if hdr.get("type", "none") == "none" else False
    if net == "ws":
        w = st.get("wsSettings", {})
        tr = {"type": "ws", "path": w.get("path", "/")}
        host = w.get("host") or (w.get("headers") or {}).get("Host")
        if host:
            tr["headers"] = {"Host": host}
        return tr
    if net == "grpc":
        return {"type": "grpc",
                "service_name": st.get("grpcSettings", {}).get("serviceName", "")}
    if net == "httpupgrade":
        h = st.get("httpupgradeSettings", {})
        tr = {"type": "httpupgrade", "path": h.get("path", "/")}
        if h.get("host"):
            tr["host"] = h["host"]
        return tr
    return False   # xhttp и прочее — на телефоне пропускаем


def xray_to_singbox(tag, ob):
    """Сервер в формате Xray → сервер sing-box. None — не переводится."""
    p = ob.get("protocol")
    st = ob.get("streamSettings") or {}
    s = ob.get("settings") or {}
    if p == "hysteria":
        t = st.get("tlsSettings", {})
        tls = {"enabled": True, "server_name": t.get("serverName") or s.get("address"),
               "alpn": t.get("alpn") or ["h3"]}
        if t.get("allowInsecure"):
            tls["insecure"] = True
        return {"type": "hysteria2", "tag": tag, "server": s.get("address"),
                "server_port": int(s.get("port") or 443),
                "password": st.get("hysteriaSettings", {}).get("auth", ""), "tls": tls}
    tr = _sb_transport(st)
    if tr is False:
        return None
    if p in ("vless", "vmess"):
        v = (s.get("vnext") or [{}])[0]
        u = (v.get("users") or [{}])[0]
        out = {"type": p, "tag": tag, "server": v.get("address"),
               "server_port": int(v.get("port") or 443), "uuid": u.get("id", "")}
        if p == "vless":
            if u.get("flow"):
                out["flow"] = u["flow"]
        else:
            out["security"] = u.get("security", "auto")
            out["alter_id"] = int(u.get("alterId", 0))
    elif p == "trojan":
        v = (s.get("servers") or [{}])[0]
        out = {"type": "trojan", "tag": tag, "server": v.get("address"),
               "server_port": int(v.get("port") or 443), "password": v.get("password", "")}
    elif p == "shadowsocks":
        v = (s.get("servers") or [{}])[0]
        return {"type": "shadowsocks", "tag": tag, "server": v.get("address"),
                "server_port": int(v.get("port") or 443), "method": v.get("method", ""),
                "password": v.get("password", "")}
    else:
        return None
    if not out.get("server"):
        return None
    tls = _sb_tls(st)
    if tls:
        out["tls"] = tls
    if tr:
        out["transport"] = tr
    return out


def build_phone(s, nodes, checks=None):
    """Профиль sing-box для айфона и айпада: те же серверы и сайты, что на компе.

    «Авто» — самый быстрый живой сервер, «Европа» — для сайтов с отметкой
    «Европа». Всё, чего нет в списке, идёт напрямую. Возвращает None, если
    серверов нет.
    """
    outs, used = [], set()
    auto, geo = [], []
    for i, (name, ob) in enumerate(nodes[:MAX_NODES]):
        tag = re.sub(r"\s+", " ", str(name)).strip() or f"Сервер {i + 1}"
        base, k = tag, 2
        while tag in used or tag in ("Авто", "Европа", "Напрямую"):
            tag, k = f"{base} {k}", k + 1
        sb = xray_to_singbox(tag, ob)
        if not sb:
            continue
        used.add(tag)
        outs.append(sb)
        c = checks.get(node_key(ob)) if checks else None
        if c is not None:
            auto.append(tag)
            if c.get("strict_ok"):
                geo.append(tag)
        else:
            if not is_mobile(name):
                auto.append(tag)
            if not is_ru(name) and not is_mobile(name):
                geo.append(tag)
    if not outs:
        return None
    auto = auto or [o["tag"] for o in outs]
    geo = geo or auto
    test = {"url": PROBE_URL, "interval": "3m", "tolerance": 50}
    rules = [{"action": "sniff"},
             {"protocol": "dns", "action": "hijack-dns"},
             {"ip_is_private": True, "outbound": "Напрямую"}]
    names, _ = active_apps(s)
    if "telegram.exe" in [n.lower() for n in names]:
        rules.append({"domain_suffix": TELEGRAM_DOMAINS, "ip_cidr": TELEGRAM_IPS,
                      "outbound": "Авто"})
    geo_d = active_domains(s, geo=True)
    if geo_d:
        rules.append({"domain_suffix": geo_d, "outbound": "Европа"})
    main_d = active_domains(s, geo=False)
    main_d += [d for d in PHONE_APPLE if d not in main_d]
    rules.append({"domain_suffix": main_d, "outbound": "Авто"})
    return {
        "log": {"level": "warn"},
        "inbounds": [{"type": "tun", "tag": "tun-in", "address": ["172.19.0.1/30"],
                      "auto_route": True, "strict_route": True, "stack": "mixed"}],
        "outbounds": [dict(type="urltest", tag="Авто", outbounds=auto, **test),
                      dict(type="urltest", tag="Европа", outbounds=geo, **test),
                      *outs,
                      {"type": "direct", "tag": "Напрямую"}],
        "route": {"rules": rules, "final": "Напрямую", "auto_detect_interface": True},
    }
