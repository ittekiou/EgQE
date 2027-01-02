#!/usr/bin/env python3
"""Living RACK の新着を更新する。

rack.json の各マガジンについて、マガジンURL + "/rss" を読み、
最新3件の記事と最終更新日時（latest / latest_at）を書き込む。

手で書いた項目（title / description / cover / shelf / order）はそのまま使う。
ただし shelves.txt（棚割りの台帳）があれば、棚（shelves）と各冊の shelf / order はそちらから写す。
空になっている項目だけ、ここで埋める：
  - title, description … RSS のマガジン名と説明から
  - cover              … マガジンのページの og:image から
RSS が読めないマガジン（非公開など）は hidden にして、ページに出さない。

使い方:  python3 update_rack.py rack.json
"""
import html
import json
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone, timedelta

JST = timezone(timedelta(hours=9))
MEDIA = "{http://search.yahoo.com/mrss/}"
UA = "LivingRACK/0.2 (+https://camp-us.net/rack/)"
KEEP = 5          # 一冊あたり残す新着の数（ページでは入荷中だけ5件、ほかは3件）
PAUSE = 1.0       # 一回ごとの待ち時間（秒）。noteに負担をかけない
DESC_MAX = 80     # 説明文を自動で入れるときの最大文字数


def is_bluesky_rss(url):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.hostname == "bsky.app"
            and parsed.path.startswith("/profile/") and parsed.path.endswith("/rss"))


def fetch(url):
    if url.startswith("file:"):                     # 爺さんが手で貼ったRSS（リポジトリの中のファイル）
        with open(url[5:], "rb") as f:
            data = f.read()
        # ブラウザから写すと先頭に「This XML file does not appear…」の一行が付くので、最初の < より前は捨てる
        return data[data.find(b"<"):].strip()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml;q=0.9, text/html;q=0.8, */*;q=0.5"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
            if is_bluesky_rss(url):
                print(f"Bluesky RSS: HTTP {r.status}; Content-Type={r.headers.get('Content-Type', '')}; "
                      f"bytes={len(data)}; final_url={r.geturl()}")
            return data
    except urllib.error.HTTPError as e:
        if is_bluesky_rss(url):
            print(f"Bluesky RSS: HTTP {e.code}; Content-Type={e.headers.get('Content-Type', '')}; "
                  f"Retry-After={e.headers.get('Retry-After', '')}", file=sys.stderr)
        raise


def to_iso(pub):
    try:
        return parsedate_to_datetime(pub).astimezone(JST).isoformat()
    except Exception:
        return None


def first_sentence(text):
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    m = re.search(r"^(.+?[。！？!?])", text)
    s = m.group(1) if m else text
    return s if len(s) <= DESC_MAX else s[:DESC_MAX - 1] + "…"


def read_feed(mag_url):
    root = ET.fromstring(fetch(mag_url.rstrip("/") + "/rss"))
    ch = root.find("channel")
    info = {
        "title": (ch.findtext("title") or "").strip() if ch is not None else "",
        "description": first_sentence(ch.findtext("description")) if ch is not None else "",
    }
    items = []
    for it in root.iter("item"):
        thumb = it.find(f"{MEDIA}thumbnail")
        items.append({
            "title": (it.findtext("title") or "").strip(),
            "url": (it.findtext("link") or "").strip(),
            "date": to_iso(it.findtext("pubDate") or ""),
            "thumb": (thumb.text or "").strip() if thumb is not None and thumb.text else "",
        })
    items = [i for i in items if i["url"]]
    items.sort(key=lambda i: i["date"] or "", reverse=True)
    return info, items


def read_cover(mag_url):
    page = fetch(mag_url).decode("utf-8", "replace")
    m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', page) \
        or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image', page)
    return html.unescape(m.group(1)) if m else ""


ROW_KEEP = 12     # 新刊・図書だより・声・映像の段に並べる数
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
ATOM = "{http://www.w3.org/2005/Atom}"
YT = "{http://www.youtube.com/xml/schemas/2015}"


def any_date(s):
    """RSS（RFC 822）でも Atom（ISO 8601）でも、日本時間のISOにする。"""
    s = (s or "").strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(JST).isoformat()
    except ValueError:
        return to_iso(s)


def feed_url_of(row):
    """feed が "env:名前" なら、GitHub の Secrets から渡された環境変数を使う。
    （鍵の入ったURLを、公開の台帳に書かないため）"""
    f = row.get("feed") or ""
    if f.startswith("env:"):
        import os
        return os.environ.get(f[4:], "")
    return f


def item_image(it, fallback=""):
    enc = it.find("enclosure")
    if enc is not None and enc.get("url") and enc.get("type", "").startswith("image"):
        return enc.get("url")
    for th in it.iter(f"{MEDIA}thumbnail"):          # note / YouTube（media:group の中）
        u = th.get("url") or (th.text or "").strip()
        if u:
            return u
    im = it.find(f"{ITUNES}image")                  # ポッドキャスト
    if im is not None and im.get("href"):
        return im.get("href")
    CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
    for body in (it.findtext("description"), it.findtext(CONTENT)):   # Medium は本文（content:encoded）の中
        for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)', html.unescape(body or "")):
            u = html.unescape(m.group(1))
            if not re.search(r"emoji|avatar", u):    # 絵文字や顔アイコンは表紙にしない（Discourse など）
                return u
    return fallback


DC = "{http://purl.org/dc/elements/1.1/}"
EXCERPT_MAX = 60


def excerpt(body):
    """本文の頭を、タグを外して短く。Discourse が足す「全文を読む」「N件の投稿」などは除く。"""
    t = html.unescape(body or "")
    t = re.sub(r"<(aside|blockquote)[^>]*>.*?</\1>", " ", t, flags=re.S)   # 引用やリンクカードは除く
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"(Read full topic|全?トピック(全体)?を読む|続きを読む)", " ", t)
    t = re.sub(r"\d+\s*(posts?|件の投稿)\s*-\s*\d+\s*(participants?|人の参加者)", " ", t)
    t = re.sub(r"投稿\s*\d+\s*件\s*-\s*参加者[:：]?\s*\d+(\s*人)?", " ", t)   # 日本語表示の Discourse
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= EXCERPT_MAX else t[:EXCERPT_MAX - 1] + "…"


def read_row(feed_url, sort=True):
    """RSS（Are.na・Substack・LISTEN・stand.fm・ブログ・Bluesky）でも Atom（YouTube・はてな）でも、「段」の中身を読む。
    Are.na の <source url>（Amazon の商品ページ）があれば、そちらをリンクにする。"""
    data = fetch(feed_url)
    # Are.na の RSS には、住所の中の & がそのまま入っていることがある（XML としては壊れている）。
    # 名前の付いていない & だけを &amp; に直してから読む
    data = re.sub(rb"&(?!(?:[A-Za-z][A-Za-z0-9]*|#[0-9]+|#x[0-9A-Fa-f]+);)", b"&amp;", data)
    root = ET.fromstring(data)
    bluesky = is_bluesky_rss(feed_url)
    out = []
    if root.tag == f"{ATOM}feed":                   # YouTube など
        for e in root.iter(f"{ATOM}entry"):
            link = ""
            for l in e.findall(f"{ATOM}link"):
                if l.get("rel", "alternate") == "alternate":
                    link = l.get("href", "")
            out.append({
                "title": (e.findtext(f"{ATOM}title") or "").strip(),
                "url": link,
                "image": item_image(e),
                "who": (e.findtext(f"{ATOM}author/{ATOM}name") or "").strip(),
                "text": excerpt(e.findtext(f"{ATOM}summary") or e.findtext(f"{ATOM}content")),
                "date": any_date(e.findtext(f"{ATOM}published") or e.findtext(f"{ATOM}updated")),
            })
    else:
        ch = root.find("channel")
        ch_img = ""
        if ch is not None:
            ci = ch.find(f"{ITUNES}image")
            ch_img = (ci.get("href") if ci is not None else "") or (ch.findtext("image/url") or "")
        for it in root.iter("item"):
            src = it.find("source")
            su = src.get("url", "") if src is not None else ""
            # Are.na の <source> は Amazon の商品ページ。Discourse の <source> は RSS 自身なので使わない
            own = (it.findtext("link") or "").strip()
            desc = it.findtext("description") or ""
            to = ""
            if bluesky:
                # 末尾のURL＝その投稿が知らせている先。「空と蟻」の段は、青空を経由せずここへ直に飛ばす
                m = re.search(r"https://\S+$", desc.strip())
                to = m.group(0) if m and not m.group(0).startswith("https://bsky.app/") else ""
                # Bluesky公式RSSは、リンクカードのURLを本文の末尾に足して配る。棚では見せない
                desc = re.sub(r"\s*https?://\S+", "", desc)
            if su and not re.search(r"\.(rss|xml)(\?|$)", su) and su != feed_url:
                link = su
            else:
                link = own
            out.append({
                "block": own,                     # Are.na ならブロックのページ（重なりの照合と、Are.na へ飛ばす段のため）
                # Bluesky公式RSSにはtitleがない。本文から表示・再配信用の見出しを補う。
                "title": ((it.findtext("title") or "").strip()
                          or (excerpt(desc) if bluesky else "")),
                "url": link,
                **({"to": to} if to else {}),
                "image": item_image(it, ch_img),
                "who": (it.findtext(f"{DC}creator") or "").strip(),
                "text": excerpt(desc),
                "date": any_date(it.findtext("pubDate")),
            })
    out = [x for x in out if x["title"]]
    if bluesky:
        out = [x for x in out if x["url"]]
        if not out:
            raise ValueError("Bluesky RSS: 表示できる投稿が0件（空配信・構造変更・本文/リンク欠落）。前回データを保持")
    if sort:
        out.sort(key=lambda x: x["date"] or "", reverse=True)
    return out[:ROW_KEEP]


SITE = "https://camp-us.net"


def read_whatsnew(path, keep=10):
    """camp-us.net の WhatsNew.md から、日付の見出し（###### 2026/10/26）の下にあるリンクを新しい順に拾う。
    見出しより上（目次・常設リンク）は読まない。"""
    out, date = [], None
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^#{2,6}\s*(\d{4})/(\d{1,2})/(\d{1,2})\s*$", line)
            if m:
                y, mo, d = map(int, m.groups())
                date = datetime(y, mo, d, tzinfo=JST).isoformat()
                continue
            if not date:
                continue
            for t, u in re.findall(r"\[([^\]]+)\]\(([^)\s]+)\)", line):
                if u.startswith("/"):
                    u = SITE + u
                if u.endswith(".md"):
                    u = u[:-3] + ".html"
                out.append({"title": t.strip(), "url": u, "image": "", "date": date})
                if len(out) >= keep:
                    return out
    return out


_PREV = {}


def previous_group(url, rid, label=None):
    """前回公開した rack.json から、同じ段（と組）の中身を読む。読めなければ空。"""
    if url not in _PREV:
        try:
            _PREV[url] = json.loads(fetch(url).decode("utf-8"))
        except Exception as e:
            print(f"no previous rack ({url}): {e}", file=sys.stderr)
            _PREV[url] = {}
    for row in _PREV[url].get("rows", []):
        if row.get("id") != rid:
            continue
        for g in (row.get("groups") or [row]):
            if (g.get("label") if row.get("groups") else None) == label:
                return g
    return {}


def fill_group(grp, rid, sort=True):
    """feed が一本なら "feed"、いくつも混ぜるなら "feeds": [...]。
    一本でも取れたら items を入れ替え、全部だめなら前の中身のまま。
    手元の中身が空なら、前回公開した rack.json（camp-us.net/rack/rack.json）から借りる。"""
    # feeds の一つが ["A", "B"] のような並びなら、A がだめなときだけ B を試す（予備の住所）
    feeds = grp.get("feeds") or [grp.get("feed")]
    feeds = [f for f in feeds if f]
    if not feeds:
        return
    got, ok = [], 0
    for f in feeds:
        # feeds の一つを {"url": "...", "who": "名札"} と書けば、その一本から来たカードに名札を付ける
        # （一列に混ぜたまま、どの巣から来たかを見せるため）
        who = None
        if isinstance(f, dict):
            who = f.get("who")
            f = f.get("url") or f.get("feed") or ""
        for url in [feed_url_of({"feed": x}) for x in (f if isinstance(f, list) else [f])]:
            if not url:
                continue
            try:
                items = read_row(url, sort)
                if who:
                    for x in items:
                        x["who"] = who
                got += items
                ok += 1
                print(f"ok row {rid}: {url[:60]} ({len(items)} items)")
                time.sleep(PAUSE)
                break
            except Exception as e:
                print(f"skip row {rid}: {url[:60]}: {type(e).__name__}: {e}", file=sys.stderr)
                time.sleep(PAUSE)
    for x in got:
        to = x.pop("to", "")
        if to and rid == "sky":                 # 知らせの行き先があれば直に。なければ青空の投稿のまま
            x["url"] = to
    if ok:
        if len(feeds) > 1:
            got.sort(key=lambda x: x["date"] or "", reverse=True)
        if grp.get("channels_apart"):           # Are.na の全体フィード：新しくできた棚（チャンネル）はブロックと分けて、添え書きにする
            chans = [x for x in got if re.match(r"^https://www\.are\.na/[^/]+/[^/]+/?$", x.get("block") or "")
                     and "/block/" not in (x.get("block") or "")]
            got = [x for x in got if x not in chans]
            grp["channels"] = [{"title": x["title"], "url": x["block"], "date": x["date"]} for x in chans][:grp.get("channels_keep", 6)]
        if grp.get("link_to") == "arena":       # 押したら Are.na のブロックのページへ（貼った先ではなく、Are.na の見せ方で）
            for x in got:
                if x.get("block"):
                    x["url"] = x["block"]
        acc = grp.get("accumulate")             # 溜めていく段：前回並んでいたものの上に、新しく来たものを重ねる
        if acc:
            prev = previous_group(acc, rid, grp.get("label") if grp.get("feeds") or grp.get("label") else None)
            have = {x.get("url") for x in got}
            got += [x for x in prev.get("items", []) if x.get("url") and x.get("url") not in have]
            if sort:
                got.sort(key=lambda x: x["date"] or "", reverse=True)
            if grp.get("channels_apart"):
                seen = {c.get("url") for c in grp.get("channels", [])}
                grp["channels"] = (grp.get("channels", []) + [c for c in prev.get("channels", []) if c.get("url") not in seen])
                grp["channels"].sort(key=lambda c: c.get("date") or "", reverse=True)
                grp["channels"] = grp["channels"][:grp.get("channels_keep", 6)]
        grp["items"] = got[:grp.get("keep", ROW_KEEP)]
        for x in grp["items"]:
            if not grp.get("excerpt"):          # 抜粋を見せる組（"excerpt": true）だけ残す
                x.pop("who", None)
                x.pop("text", None)
        if grp.get("image") is False:           # 表紙を拾わない組（Discourse は絵文字やアイコンが拾われるため）
            for x in grp["items"]:
                x["image"] = ""
    elif not grp.get("items"):
        # 全部だめで、手元の台帳も空なら、前回公開した rack.json から同じ組の中身を借りてくる
        # （Actions は rack.json をリポジトリに書き戻さないので、手元の items はいつも空のまま）
        prev_url = grp.get("accumulate") or PAGE + "rack.json"
        prev = previous_group(prev_url, rid, grp.get("label") if grp.get("feeds") or grp.get("label") else None)
        if prev.get("items"):
            grp["items"] = prev["items"][:grp.get("keep", ROW_KEEP)]
            if prev.get("channels"):
                grp["channels"] = prev["channels"]
            print(f"keep row {rid}: 前回の {len(grp['items'])} items をそのまま")
        else:
            print(f"keep row {rid}: 前回の中身も見つからず", file=sys.stderr)


# ---- 🍮 新刊本｜Just Out（Are.na の棚をまるごと） ----
# Are.na の RSS は一度に10件しか配らないので、全部もらえる API のほうを読む。
# 冊数も並び順も Are.na の棚のとおり。Amazon へのリンクでないもの（LiRax の案内やチャンネル）は並べない。
# 冊数を絞りたくなったら、rack.json の新刊本の段に "keep": 16 のように書く。
ARENA_API = "https://api.are.na/v2/channels/{}/contents?per=100&page={}&sort=position&direction=desc"


def read_arena(slug):
    out, page = [], 1
    while page <= 10:
        got = json.loads(fetch(ARENA_API.format(slug, page)).decode("utf-8"))["contents"]
        for b in got:
            # RSS で読んでいたときと同じ住所になるように（&amp; だけ戻す）
            url = ((b.get("source") or {}).get("url") or "").replace("&amp;", "&")
            title = (b.get("title") or b.get("generated_title") or "").strip()
            if title and re.match(r"https://([\w-]+\.)*(amazon\.[a-z.]+|amzn\.[a-z]+)/", url):
                out.append({"block": f"https://www.are.na/block/{b['id']}", "title": title, "url": url,
                            "image": ((b.get("image") or {}).get("display") or {}).get("url", ""),
                            "date": any_date(b.get("updated_at"))})
        if len(got) < 100:
            break
        page += 1
        time.sleep(PAUSE)
    if not out:
        raise ValueError("本が一冊も読めない")
    return out


def fill_books(row):
    """API が読めない日は RSS の10冊を先に並べ、残りは前回公開した棚から補う。両方だめなら前回のまま。"""
    slug = row["feed"].split("/feed/")[0].rstrip("/").rsplit("/", 1)[-1]
    try:
        items = read_arena(slug)
        print(f"ok row books: Are.na の棚から {len(items)}冊")
    except Exception as e:
        print(f"skip row books api: {type(e).__name__}: {e}", file=sys.stderr)
        fill_group(row, "books", row.get("sort", True))
        items = row.get("items") or []
        have = {x["url"] for x in items}
        items += [x for x in previous_group(PAGE + "rack.json", "books").get("items", []) if x.get("url") not in have]
    row["items"] = items[:row["keep"]] if row.get("keep") else items


# ---- 🎋 蔵出し｜Dug Out（BASE の古書店「処 SHO」の棚） ----
# 店のRSSは「いま並んでいる本」しか知らない。消えた本は、箱に残した台帳 docs/rack/dugout.json と
# 見くらべて、こちらで覚えておく（items＝雪中蔵出し、gone＝雨後旅立ち）。台帳は Actions が書く。
# 棚の設定はここに書いてあるので、rack.json は触らなくてよい。
DUGOUT = {
    "id": "dugout",
    "name": "🎋 蔵出し｜Dug Out",
    "note": "掘り出した本。処 SHOへ。",
    "kind": "dugout",
    "link": "https://ezyp.theshop.jp",
    "linkLabel": "お店 ↗",
    "feed": "https://thebase.com/note_store/note_store_apps_rss/feed/8ea6d0a2db14008249b36dfca83c19177d79afd3",
    "talk_feed": "https://ez.discourse.group/c/5-category/5.rss",   # BBB屋の「古書店 -処-」の部屋
}
TALK_FEED_FULL = 25      # 部屋のRSSにこれより少なければ、話題は全部載っていると見てよい
DUGOUT_FULL = 10         # RSSにこれ以上並んでいて、古い端から消えた本は「押し出された」かもしれないので、旅立たせない
DUGOUT_CLOSED_DAYS = 3   # 二冊以上がいっぺんに消えたら店の都合と見て、この日数だけ待つ


def read_dugout(feed_url):
    data = re.sub(rb"&(?!(?:[A-Za-z][A-Za-z0-9]*|#[0-9]+|#x[0-9A-Fa-f]+);)", b"&amp;", fetch(feed_url))
    root = ET.fromstring(data)
    if root.find("channel") is None:
        raise ValueError("RSS の形ではない")
    out = []
    for it in root.iter("item"):
        price = next(((e.text or "").strip() for e in it if e.tag.endswith("}price")), "")
        voice = re.search(r"https://listen\.style/p/[\w-]+/[\w-]+", html.unescape(it.findtext("description") or ""))
        x = {
            "title": (it.findtext("title") or "").strip(),
            "url": (it.findtext("link") or "").strip(),
            "image": item_image(it),
            "price": price,
            "voice": voice.group(0) if voice else "",
            "listed": any_date(it.findtext("pubDate")) or "",
            # 棚に出た日：pubDate は商品を登録した時刻らしいので、更新時刻のほうを使う。
            # 一度決めたら fill_dugout が引き継ぐので、あとで説明を直しても変わらない
            "date": any_date(it.findtext("lastBuildDate")) or any_date(it.findtext("pubDate")),
        }
        if x["title"] and x["url"]:
            out.append(x)
    return out


def same_url(url, body):
    """body の中に url がそのまま出てくるか（items/17 が items/171 に当たらないように、後ろも見る）。"""
    return bool(url) and re.search(re.escape(url) + r"(?![\w-])", body) is not None


def attach_talk(feed_url, books, first):
    """💬 談る：BBB屋の「古書店 -処-」の部屋から、その本の話題を探して結ぶ。
    話題の一つ目の書き込みに、その本の「お店のURL」か「語り（LISTEN）のURL」があれば、その本の話題。
    いくつもあれば、題に書名が入っているもの、次に新しいものを選ぶ。見つからなければ戸は出さない。
    部屋が読めない日や、話題が古くてRSSから押し出されたときは、前回の戸をそのまま使う。"""
    talks, full = None, False
    try:
        items = list(ET.fromstring(fetch(feed_url)).iter("item"))
        full = len(items) >= TALK_FEED_FULL
        talks = [{"title": (it.findtext("title") or "").strip(),
                  "url": (it.findtext("link") or "").strip(),
                  "date": any_date(it.findtext("pubDate")) or "",
                  "body": html.unescape(it.findtext("description") or "")} for it in items]
    except Exception as e:
        print(f"skip dugout talk: {type(e).__name__}: {e}", file=sys.stderr)
    for x in books:
        name = re.split(r"[｜|（(]", x["title"])[0].strip()
        hit = [t for t in talks or [] if t["url"].startswith("https://")
               and (same_url(x["url"], t["body"]) or same_url(x.get("voice"), t["body"]))]
        if hit:
            x["talk"] = max(hit, key=lambda t: (bool(name) and name in t["title"], t["date"]))["url"]
        else:
            x["talk"] = (first.get(x["url"]) or {}).get("talk", "") if talks is None or full else ""
    if talks is not None:
        print(f"ok dugout talk: {len(talks)} topics, {sum(1 for x in books if x['talk'])} books")


def previous_dugout(ledger=None):
    """前回の棚。まず箱の中の台帳（docs/rack/dugout.json）を読む。
    台帳がまだない・壊れているときは、前回公開した rack.json から借りる。
    返り値：(前回の棚, 台帳に書いてよいか)。前回がわからないときは、空の履歴で台帳を上書きしない。"""
    broken = False
    if ledger:
        try:
            with open(ledger, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d.get("items"), list) and isinstance(d.get("gone"), list):
                return d, True
            broken = True
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"dugout.json が読めない: {e}", file=sys.stderr)
            broken = True
    url = PAGE + "rack.json"
    for i in range(3):
        if _PREV.get(url, {}).get("rows"):
            break
        if i:
            time.sleep(5)
        _PREV.pop(url, None)
        previous_group(url, "dugout")
    known = bool(_PREV.get(url, {}).get("rows"))
    if not known:
        print("row dugout: 前回の棚がわからないので、台帳には書かない", file=sys.stderr)
    return previous_group(url, "dugout"), known and not broken


def save_dugout(ledger, row):
    d = {k: row[k] for k in ("items", "gone", "closed_since") if k in row}
    with open(ledger + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
        f.write("\n")
    import os
    os.replace(ledger + ".tmp", ledger)


def fill_dugout(row, now=None, ledger=None):
    now = now or datetime.now(JST).replace(microsecond=0)
    prev, known = previous_dugout(ledger)
    live, gone = prev.get("items", []), prev.get("gone", [])
    try:
        cur = read_dugout(row["feed"])
    except Exception as e:                      # 読めない日は、前回の棚のまま
        print(f"skip row dugout: {type(e).__name__}: {e}", file=sys.stderr)
        row["items"], row["gone"] = live, gone
        if prev.get("closed_since"):
            row["closed_since"] = prev["closed_since"]
        return
    have = {x["url"] for x in cur}
    first = {x["url"]: x for x in gone + live}
    for x in cur:                               # 前からある本は、棚に出た日をそのまま
        old = first.get(x["url"])
        if old and old.get("date"):
            x["date"] = old["date"]
    missing = [x for x in live if x["url"] not in have]
    stay = []
    row.pop("closed_since", None)
    if not cur and len(live) >= 2:
        since = prev.get("closed_since") or now.isoformat()
        if now - datetime.fromisoformat(since) < timedelta(days=DUGOUT_CLOSED_DAYS):
            row["closed_since"] = since
            stay, missing = missing, []
            print("row dugout: 全部いっぺんに消えた。店の都合かもしれないので、前回のまま待つ")
    elif len(cur) >= DUGOUT_FULL:
        oldest = min(x["listed"] for x in cur)
        fresh = sum(1 for x in cur if x["url"] not in first)
        pushed = [x for x in missing if x.get("held") or (fresh and x.get("listed", "") < oldest)]
        for x in pushed:
            x["held"] = True
            print(f"row dugout: 確認待ち（RSSの端から押し出されたかも）: {x['title']}")
        stay = pushed
        missing = [x for x in missing if x not in pushed]
    for x in missing:
        print(f"row dugout: 雨後旅立ち: {x['title']}")
    left = [{"title": x["title"], "url": x["url"], "image": x.get("image", ""), "voice": x.get("voice", ""),
             "talk": x.get("talk", ""), "date": x.get("date"), "left": now.isoformat()} for x in missing]
    items = cur + stay
    for x in items:
        x["text"] = "　".join(t for t in ("❄️ 雪中蔵出し", x.get("price", "")) if t)
    items.sort(key=lambda x: x.get("date") or "", reverse=True)
    row["items"] = items
    # RSSに戻ってきた本は、旅立ちから外す
    row["gone"] = sorted(left + [x for x in gone if x["url"] not in have], key=lambda x: x["left"], reverse=True)
    if row.get("talk_feed"):
        attach_talk(row["talk_feed"], row["items"] + row["gone"], first)
    if ledger and known:
        save_dugout(ledger, row)
    print(f"ok row dugout: 雪中 {len(row['items'])} / 雨後 {len(row['gone'])}")


# ---- 🎙 聲の段の戸：🐝 rooom の記事と、📮 PairCast のお便り ----
# 🐝 は蜜壺（github.com/ittekiou/Honeystack）が書く踏み石帳から。回のURL → その回の記事のURL。
STONES = "https://raw.githubusercontent.com/ittekiou/Honeystack/main/stones.json"
BEES_KEEP = 3     # 一枚のカードに並べる 🐝 の数（新しいものから）
PAIRCAST = {      # LISTEN の番組名 → PairCast の番組ページ。番組を足したら、ここに一行
    "twilight": "https://www.paircast.jp/programs/0074",     # 六文銭
    "hokkaido": "https://www.paircast.jp/programs/0075",     # 北海道之聲
    "dialektik": "https://www.paircast.jp/programs/0076",    # Dear LekTik!
    "aivism": "https://www.paircast.jp/programs/0077",       # AIv♡ISM
}


def episode_key(url):
    """https://listen.style/p/番組/回 の形なら (番組, 回)。違えば None。"""
    m = re.match(r"https://listen\.style/p/([\w-]+)/([\w-]+)/?(?:[?#].*)?$", url or "")
    return m.groups() if m else None


def attach_bees(row):
    """聲の段の LISTEN の回に 🐝 と 📮 を結ぶ。踏み石帳が読めない日は、前回の 🐝 をそのまま使う。"""
    try:
        stones = {episode_key(u): v for u, v in json.loads(fetch(STONES).decode("utf-8"))["stones"].items()}
    except Exception as e:
        print(f"skip bees: {type(e).__name__}: {e}", file=sys.stderr)
        stones = None
    n = 0
    for grp in (row.get("groups") or [row]):
        before = {}
        if stones is None:
            prev = previous_group(PAGE + "rack.json", row.get("id"), grp.get("label") if row.get("groups") else None)
            before = {episode_key(x.get("url")): x.get("bees", []) for x in prev.get("items", [])}
        for x in grp.get("items", []):
            key = episode_key(x.get("url"))
            x.pop("bees", None)
            x.pop("letter", None)
            if not key:
                continue
            if stones is None:
                bees = before.get(key, [])
            else:
                bees = [{"title": b["title"], "url": b["url"]} for b in
                        sorted(stones.get(key, []), key=lambda b: b.get("date") or "", reverse=True)
                        if b.get("url", "").startswith("https://rooom.listen.style/")][:BEES_KEEP]
            if bees:
                x["bees"] = bees
                n += 1
            if key[0] in PAIRCAST:
                x["letter"] = PAIRCAST[key[0]]
    print(f"ok bees: {n} episodes" + ("" if stones is not None else "（前回のまま）"))


FEED_KEEP = 20    # 一本のRSSに載せる数（リーダー側は前の分を覚えているので、少なめでよい）
PAGE = SITE + "/rack/"
PR_NOTE = "新刊の項目にはAmazonアソシエイトリンクを含みます（PR）。"


def collect_entries(rack):
    """棚の中身を、RSSの一項目ずつに並べる。どの段・どの棚のものかの札を付けておく。
    雑誌は冊ごとではなく記事ごと（同じ日に同じ冊へ何本入っても取りこぼさない）。"""
    out = []

    def add(it, cat, tags, pr=False):
        if it.get("title") and it.get("url"):
            out.append({"date": it.get("date") or "", "title": it["title"], "url": it["url"],
                        "image": it.get("image") or it.get("thumb") or "",
                        "text": ((it.get("who") + "：") if it.get("who") else "") + (it.get("text") or ""),
                        "cat": cat, "tags": tags, "pr": pr})

    for row in rack.get("rows", []):
        name, rid = row.get("name", ""), row.get("id", "")
        pr = row.get("kind") == "book"              # 新刊の段はAmazonアソシエイトリンク
        for grp in (row.get("groups") or [row]):
            cat = name + ("｜" + grp["label"] if grp.get("label") and grp is not row else "")
            for it in grp.get("items", []):
                add(it, cat, {"row:" + rid}, pr)
    for m in rack.get("magazines", []):
        if m.get("hidden"):
            continue
        tags = {"row:magazines", "shelf:" + (m.get("shelf") or "")}
        for it in m.get("latest", []):
            add(it, "📬 雑誌｜" + (m.get("title") or ""), tags)
    return out


def write_feed(entries, out, title, desc, page=PAGE):
    """entries を新しい順に FEED_KEEP 件、RSS 2.0 で書き出す。同じURLは一つにまとめる。"""
    from xml.sax.saxutils import escape as esc
    from email.utils import format_datetime
    seen, items = set(), []
    for e in sorted(entries, key=lambda e: e["date"], reverse=True):
        if e["url"] not in seen:
            seen.add(e["url"])
            items.append(e)
    items = items[:FEED_KEEP]

    def rfc(d):
        try:
            return format_datetime(datetime.fromisoformat(d))
        except Exception:
            return ""

    name = out.replace("\\", "/").rsplit("/", 1)[-1]
    if any(e["pr"] for e in items):
        desc += PR_NOTE
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">',
        "<channel>",
        f"<title>{esc(title)}</title>",
        f"<link>{page}</link>",
        f'<atom:link href="{PAGE}{name}" rel="self" type="application/rss+xml"/>',
        f"<description>{esc(desc)}</description>",
        "<language>ja</language>",
        f"<lastBuildDate>{format_datetime(datetime.now(JST).replace(microsecond=0))}</lastBuildDate>",
    ]
    for e in items:
        d = esc(e["cat"]) + ("（PR）" if e["pr"] else "")
        if e.get("text"):
            d += esc("<br>" + e["text"])
        if e["image"]:
            d += esc(f'<br><img src="{e["image"]}" alt="">')
        lines += ["<item>",
                  f"<title>{esc(e['title'])}</title>",
                  f"<link>{esc(e['url'])}</link>",
                  f'<guid isPermaLink="true">{esc(e["url"])}</guid>',
                  f"<category>{esc(e['cat'])}</category>",
                  f"<description>{d}</description>"]
        if rfc(e["date"]):
            lines.append(f"<pubDate>{rfc(e['date'])}</pubDate>")
        if e["image"]:
            lines.append(f'<media:thumbnail url="{esc(e["image"])}"/>')
        lines.append("</item>")
    lines += ["</channel>", "</rss>", ""]
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"feed: {len(items)} items -> {out}")


def write_feeds(rack, folder):
    """ぜんぶ（feed.xml）、段ごと（feed-books.xml など）、雑誌の棚ごと（feed-shelf-walk.xml など）。"""
    import os
    entries = collect_entries(rack)
    base = "Living RACKs｜SCREP -処-"
    motto = "束はあちこちに。表紙はここに。"
    write_feed(entries, os.path.join(folder, "feed.xml"), base,
               motto + "本・便り・聲・雑誌・紀要の新着。")
    for row in rack.get("rows", []) + [{"id": "magazines", "name": "📬 雑誌｜SCREP -処-"}]:
        sub = [e for e in entries if "row:" + row["id"] in e["tags"]]
        write_feed(sub, os.path.join(folder, f"feed-{row['id']}.xml"),
                   f"{base}｜{row['name']}", motto + row.get("note", ""))
    for sh in rack.get("shelves", []):
        sub = [e for e in entries if "shelf:" + sh["id"] in e["tags"]]
        write_feed(sub, os.path.join(folder, f"feed-shelf-{sh['id']}.xml"),
                   f"{base}｜{sh['name']}", motto + "noteマガジンの棚。" + sh.get("note", ""))


def read_shelves(path):
    """shelves.txt を読む。「## 棚id 名前 ｜ 添え書き」が棚、その下のマガジンURLが中身（並び順のまま）。
    返り値：(棚の一覧, {マガジンid: (棚id, 棚の中の順)})"""
    shelves, place, cur, n = [], {}, None, 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or (line.startswith("#") and not line.startswith("## ")):
                continue
            if line.startswith("## "):
                head = line[3:].strip()
                head, _, note = head.partition("｜")
                sid, _, name = head.strip().partition(" ")
                cur = {"id": sid, "name": name.strip(), "note": note.strip()}
                shelves.append(cur)
                n = 0
                continue
            m = re.search(r"/m/(m[0-9a-f]{12})", line)
            if m and cur:
                n += 1
                place.setdefault(m.group(1), (cur["id"], n))   # 二つの棚に書いたら、先のほうを使う
    return shelves, place


def main(path):
    with open(path, encoding="utf-8") as f:
        rack = json.load(f)

    # 新しいマガジン：docs/rack/feeds/magazines.txt に書かれた /m/ の URL のうち、台帳にない冊を足す
    # （棚は空のまま＝「まだ棚のないもの」。題名と表紙はこのあと自動で入る）
    txt = rack.get("magazine_list", "docs/rack/feeds/magazines.txt")
    try:
        with open(txt, encoding="utf-8") as f:
            listed = re.findall(r"/m/(m[0-9a-f]{12})", f.read())
        have = {m["id"] for m in rack["magazines"]}
        n = 0
        for mid in dict.fromkeys(listed):
            if mid not in have:
                rack["magazines"].append({"id": mid, "title": "", "cover": "", "description": "",
                                          "count": None, "shelf": "", "order": 900 + n,
                                          "latest_at": None, "latest": []})
                n += 1
        print(f"magazines.txt: {len(set(listed))} listed, {n} new")
    except FileNotFoundError:
        pass

    # 棚割り：docs/rack/feeds/shelves.txt があれば、棚の一覧と各冊の棚・順をそこから写す
    # （書いていない冊は棚を空に＝「まだ棚のないもの」。shelves.txt にだけ書いた冊も、ここで台帳に足す）
    stxt = rack.get("shelf_list", "docs/rack/feeds/shelves.txt")
    try:
        shelves, place = read_shelves(stxt)
        rack["shelves"] = shelves
        have = {m["id"] for m in rack["magazines"]}
        for mid in place:
            if mid not in have:
                rack["magazines"].append({"id": mid, "title": "", "cover": "", "description": "",
                                          "count": None, "shelf": "", "order": 0,
                                          "latest_at": None, "latest": []})
        loose = 0
        for m in rack["magazines"]:
            if m["id"] in place:
                m["shelf"], m["order"] = place[m["id"]]
            else:
                m["shelf"] = ""
                if (m.get("order") or 0) < 900:
                    m["order"] = 900 + loose
                loose += 1
        print(f"shelves.txt: {len(shelves)} shelves, {len(place)} placed, {loose} not on a shelf")
    except FileNotFoundError:
        pass

    for m in rack["magazines"]:
        m.setdefault("url", f"https://note.com/takahashihajime/m/{m['id']}")
        try:
            info, items = read_feed(m["url"])
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):        # 非公開・削除など
                m["hidden"] = True
            print(f"skip {m['id']}: {e}", file=sys.stderr)
            time.sleep(PAUSE)
            continue
        except Exception as e:              # 一冊失敗しても、ほかは続ける
            print(f"skip {m['id']}: {e}", file=sys.stderr)
            time.sleep(PAUSE)
            continue
        m.pop("hidden", None)
        if not m.get("title"):
            m["title"] = info["title"]
        if not m.get("description"):
            m["description"] = info["description"]
        m["latest"] = items[:KEEP]
        m["latest_at"] = items[0]["date"] if items else None
        time.sleep(PAUSE)

        if not m.get("cover"):
            try:
                m["cover"] = read_cover(m["url"])
            except Exception as e:
                print(f"no cover {m['id']}: {e}", file=sys.stderr)
            time.sleep(PAUSE)
        print(f"ok {m['id']}: {m['title'][:30]}")

    # 🎋 蔵出しの段を、新刊本のすぐあとに足す（台帳に書いてあれば、そちらを使う）
    rows = rack.setdefault("rows", [])
    if not any(r.get("id") == "dugout" for r in rows):
        at = next((i + 1 for i, r in enumerate(rows) if r.get("id") == "books"), 0)
        rows.insert(at, dict(DUGOUT))

    for row in rack.get("rows", []):
        if row.get("id") == "dugout":
            try:
                import os
                fill_dugout(row, ledger=os.path.join(os.path.dirname(path) or ".", "dugout.json"))
            except Exception as e:              # 古書の棚で転んでも、ほかの段は続ける
                print(f"skip row dugout: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        if row.get("id") == "books" and "www.are.na/" in (row.get("feed") or ""):
            fill_books(row)
            continue
        # 段の中を仕切るときは "groups": [{label, feeds, keep}, ...]。仕切らないなら段そのものが一つの組
        src = row.get("source", "")
        if src.startswith("whatsnew:"):
            try:
                row["items"] = read_whatsnew(src[9:], row.get("keep", 10))
                print(f"ok row {row.get('id')}: {len(row['items'])}")
            except Exception as e:
                print(f"skip row {row.get('id')}: {e}", file=sys.stderr)
            continue
        for grp in (row.get("groups") or [row]):
            fill_group(grp, row.get("id"), row.get("sort", True))
        if row.get("id") == "voice":
            try:
                attach_bees(row)
            except Exception as e:              # 戸が付かなくても、段はそのまま並べる
                print(f"skip bees: {type(e).__name__}: {e}", file=sys.stderr)

    # 段どうしの重なり：「"skip_dupes_of": ["books"]」と書いた段からは、
    # その段（新刊本など）にもう並んでいるのと同じリンク先を外す。新刊は新刊の段にだけ並べる。
    byid = {r.get("id"): r for r in rack.get("rows", [])}
    for row in rack.get("rows", []):
        for oid in row.get("skip_dupes_of", []):
            other = byid.get(oid) or {}
            seen = {u for g in (other.get("groups") or [other]) for x in g.get("items", [])
                    for u in (x.get("url"), x.get("block")) if u}
            for grp in (row.get("groups") or [row]):
                before = len(grp.get("items", []))
                grp["items"] = [x for x in grp.get("items", [])
                                if x.get("url") not in seen and x.get("block") not in seen]
                if before != len(grp["items"]):
                    print(f"row {row.get('id')}: {before - len(grp['items'])} items also in {oid}, skipped")

    # 照合用の block は台帳に残さない
    for row in rack.get("rows", []):
        for grp in (row.get("groups") or [row]):
            for x in grp.get("items", []):
                x.pop("block", None)

    rack["updated"] = datetime.now(JST).replace(microsecond=0).isoformat()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rack, f, ensure_ascii=False, indent=2)
        f.write("\n")

    # 同じ中身を、RSSでも配る（rack.json の隣に feed.xml）
    import os
    try:
        write_feeds(rack, os.path.dirname(path) or ".")
    except Exception as e:
        print(f"no feed: {e}", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "rack.json")
