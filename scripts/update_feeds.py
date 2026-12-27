#!/usr/bin/env python3
"""
Обновляет data/feeds.js: последние видео YouTube-канала и последние посты публичного Telegram-канала.
Только стандартная библиотека Python 3.8+, никаких ключей и установок не нужно.

Запуск вручную (на своём компьютере):   python scripts/update_feeds.py
Автоматически на GitHub:                .github/workflows/update-feeds.yml (раз в 30 минут)
"""
import html
import json
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

# ============================== НАСТРОЙКИ ==============================
YOUTUBE_CHANNEL_URL = "https://www.youtube.com/@EpilogueVoss"   # твой личный канал
YOUTUBE_CHANNEL_ID = ""        # можно вписать вручную (начинается с UC...), если автопоиск не сработает
TELEGRAM_CHANNEL = "GigaSynapse"                                # публичный канал, без @
TELEGRAM_HOSTS = ["t.me", "telegram.me", "telegram.dog"]        # запасные адреса, если t.me не открывается
MAX_ITEMS = 10                                                  # сколько последних элементов хранить
# ======================================================================

OUT_FILE = Path(__file__).resolve().parent.parent / "data" / "feeds.js"
UA = "Mozilla/5.0 (compatible; SiteFeedBot/1.0)"


def fetch(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept-Language": "ru,en;q=0.8",
                "Cookie": "CONSENT=YES+1; SOCS=CAI",     # пропускает окно согласия YouTube
            })
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:                           # сеть может моргнуть: пробуем ещё раз
            last = e
            time.sleep(2 * (i + 1))
    raise last


# ------------------------------- YouTube -------------------------------
def find_channel_id(page):
    patterns = (
        r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"',
        r'<meta itemprop="(?:identifier|channelId)" content="(UC[\w-]{22})"',
        r'"externalId":"(UC[\w-]{22})"',
        r'"channelId":"(UC[\w-]{22})"',
    )
    for p in patterns:
        m = re.search(p, page)
        if m:
            return m.group(1)
    return None


def parse_youtube_feed(xml_text, limit=MAX_ITEMS):
    ns = {"a": "http://www.w3.org/2005/Atom",
          "yt": "http://www.youtube.com/xml/schemas/2015",
          "media": "http://search.yahoo.com/mrss/"}
    root = ET.fromstring(xml_text.encode("utf-8"))
    items = []
    for e in root.findall("a:entry", ns):
        vid = (e.findtext("yt:videoId", default="", namespaces=ns) or "").strip()
        title = (e.findtext("a:title", default="", namespaces=ns) or "").strip()
        if not vid or not title:
            continue
        thumb = ""
        t = e.find("media:group/media:thumbnail", ns)
        if t is not None:
            thumb = t.get("url", "")
        items.append({
            "id": vid,
            "title": title,
            "url": "https://www.youtube.com/watch?v=" + vid,
            "date": (e.findtext("a:published", default="", namespaces=ns) or "").strip(),
            "image": thumb or "https://i.ytimg.com/vi/%s/hqdefault.jpg" % vid,
        })
    return items[:limit]


def get_youtube():
    cid = YOUTUBE_CHANNEL_ID.strip()
    if not cid:
        cid = find_channel_id(fetch(YOUTUBE_CHANNEL_URL))
    if not cid:
        raise RuntimeError("не нашёл ID канала: впиши его в YOUTUBE_CHANNEL_ID")
    xml_text = fetch("https://www.youtube.com/feeds/videos.xml?channel_id=" + cid)
    return parse_youtube_feed(xml_text)


# ------------------------------- Telegram -------------------------------
def clean_text(fragment):
    s = re.sub(r"<br\s*/?>", "\n", fragment)
    s = re.sub(r"</(?:p|div)>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def parse_telegram(page, channel, limit=MAX_ITEMS):
    items = []
    for block in re.split(r'<div class="tgme_widget_message_wrap', page)[1:]:
        m = re.search(r'data-post="([^"]+)"', block)
        if not m:
            continue
        post = m.group(1)                                   # например GigaSynapse/12
        tm = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', block, re.S)
        text = clean_text(tm.group(1)) if tm else ""
        im = re.search(r"background-image:url\('([^']+)'\)", block)
        image = html.unescape(im.group(1)) if im else ""
        dm = re.search(r'<time[^>]*datetime="([^"]+)"', block)
        date = dm.group(1) if dm else ""
        if not text and not image:
            continue                                        # служебные сообщения пропускаем
        if len(text) > 700:
            text = text[:700].rstrip() + "…"
        items.append({"id": post, "url": "https://t.me/" + post, "date": date, "text": text, "image": image})
    items.reverse()                                          # на странице старые сверху, нам нужны новые первыми
    return items[:limit]


def get_telegram():
    last = None
    for host in TELEGRAM_HOSTS:
        try:
            items = parse_telegram(fetch("https://%s/s/%s" % (host, TELEGRAM_CHANNEL)), TELEGRAM_CHANNEL)
            if items:
                return items
            last = RuntimeError("на %s нет постов (канал приватный или веб-просмотр отключён)" % host)
        except Exception as e:
            last = e
    raise last


# ------------------------------- Запись -------------------------------
def load_old():
    try:
        txt = OUT_FILE.read_text(encoding="utf-8")
        m = re.search(r"window\.FEEDS\s*=\s*(\{.*\})\s*;", txt, re.S)
        return json.loads(m.group(1))
    except Exception:
        return {}


def main():
    old = load_old()
    new = dict(old)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    failures = 0
    for key, fn in (("youtube", get_youtube), ("telegram", get_telegram)):
        try:
            items = fn()
            if not items:
                raise RuntimeError("пустой список")
            if items != (old.get(key) or {}).get("items"):
                new[key] = {"updated": now, "items": items}      # дата меняется только если появилось новое
                print("%s: обновлено, элементов: %d" % (key, len(items)))
            else:
                print("%s: без изменений" % key)
        except Exception as e:
            failures += 1
            print("%s: ОШИБКА, оставляю старые данные: %s" % (key, e), file=sys.stderr)
            new.setdefault(key, {"updated": None, "items": []})
    if new != old:
        OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
        OUT_FILE.write_text("/* Генерируется scripts/update_feeds.py, вручную не правь */\nwindow.FEEDS = "
                            + json.dumps(new, ensure_ascii=False, indent=1) + ";\n", encoding="utf-8")
        print("data/feeds.js записан")
    sys.exit(1 if failures == 2 else 0)


if __name__ == "__main__":
    main()
