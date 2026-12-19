"""
Veer Elevator Solution: Google Business Profile auto-poster.

Rules:
  * Har `days_between_posts` din mein ek post; product aur blog baari-baari.
  * Product: config.yaml ki list se, order mein. Keyword rotate hota hai aur
    description mein hona hi chahiye. Button baari-baari: Learn more (product
    link) / Call now.
  * Blog: WordPress se, sabse naya pehle (jo abhi tak post nahi hua). Button
    hamesha Learn more (blog link). Description mein blog ka title aur blog ke
    starting answer wala keyword hona hi chahiye.
  * Post ka text content bank (bank_products.yaml / bank_blogs.yaml) se;
    naye blog ka text uske title + starting answer se. Image usi page se.
  * Taiyar post Make.com webhook ko jaati hai; Make use GMB par daalta hai.

Commands:
  python gmb_autopost.py prepare [--force]            # post taiyar karo -> pending.json
  python gmb_autopost.py publish                      # pending.json Make.com ko bhejo
  python gmb_autopost.py preview                      # sirf dikhao, kuch save nahi
  python gmb_autopost.py check                        # content bank ki saari posts check karo
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import time
import requests
import yaml
from bs4 import BeautifulSoup
from PIL import Image

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config.yaml"
STATE_FILE = ROOT / "state.json"
PENDING_FILE = ROOT / "pending.json"
LOG_FILE = ROOT / "posts_log.csv"
IMG_DIR = ROOT / "post-images"

IST = timezone(timedelta(hours=5, minutes=30))
# GitHub ke servers par IPv6 nahi chalta, aur website (Hostinger) IPv6 address bhi deti hai.
# Isliye sirf IPv4 se connect karo, warna "Network is unreachable" aata hai.
import socket
import urllib3.util.connection as _u3c
_u3c.allowed_gai_family = lambda: socket.AF_INET

UA = {"User-Agent": "Mozilla/5.0 (compatible; VeerGMBAutoPost/1.0)"}
MAX_SUMMARY = 1500  # GBP limit


# ---------------------------------------------------------------- helpers
def load_config() -> dict:
    return yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8"))


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {
        "last_post_date": None,
        "next_type": None,
        "product_index": 0,
        "product_button_next": "LEARN_MORE",
        "page_post_counts": {},
        "page_last_image": {},
        "blogs_posted": [],
    }


def save_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def today_ist():
    return datetime.now(IST).date()


def get(url: str, tries: int = 3, **kw) -> requests.Response:
    """Website kabhi slow ho ya jawab na de to 3 baar ruk-ruk kar dobara koshish."""
    for n in range(1, tries + 1):
        try:
            r = requests.get(url, headers=UA, timeout=30, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            print(f"Website se jawab nahi mila ({n}/{tries}): {url} -> {e}")
            if n == tries:
                raise
            time.sleep(20 * n)


def clean_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg", "form", "iframe"]):
        t.decompose()
    text = soup.get_text("\n")
    lines = [re.sub(r"\s+", " ", l).strip() for l in text.splitlines()]
    return "\n".join(l for l in lines if l)


def base_image_name(url: str) -> str:
    """'.../Home-Lift-300x200.webp' -> 'home-lift'"""
    name = Path(urlparse(url).path).stem.lower()
    return re.sub(r"-\d+x\d+$", "", name)


# ---------------------------------------------------------------- WordPress
def fetch_blogs(site: str) -> list[dict]:
    blogs, page = [], 1
    while True:
        r = requests.get(
            f"{site}/wp-json/wp/v2/posts",
            params={"per_page": 100, "page": page, "orderby": "date", "order": "desc",
                    "_fields": "id,date,link,title,content,yoast_head_json"},
            headers=UA, timeout=60,
        )
        if r.status_code == 400 and page > 1:
            break
        r.raise_for_status()
        items = r.json()
        for p in items:
            og = (p.get("yoast_head_json") or {}).get("og_image") or []
            blogs.append({
                "id": p["id"],
                "date": p["date"],
                "url": p["link"],
                "title": BeautifulSoup(p["title"]["rendered"], "html.parser").get_text().strip(),
                "html": p["content"]["rendered"],
                "featured": og[0]["url"] if og else None,
            })
        if page >= int(r.headers.get("X-WP-TotalPages", 1)):
            break
        page += 1
    blogs.sort(key=lambda b: b["date"], reverse=True)
    return blogs


def blog_opening(html: str, max_chars: int = 1500) -> str:
    """Blog ka starting answer: pehle heading se pehle ke paragraphs."""
    soup = BeautifulSoup(html, "html.parser")
    parts = []
    for el in soup.find_all(["p", "h2", "h3", "table", "ul", "ol"]):
        if el.name in ("h2", "h3", "table") and parts:
            break
        if el.name == "p":
            t = el.get_text(" ", strip=True)
            if t:
                parts.append(t)
        if sum(len(p) for p in parts) > max_chars:
            break
    return "\n".join(parts)


def page_main(url: str) -> tuple[str, str, list[str]]:
    """Product page: (title, main text, content images in page order)."""
    html = get(url).text
    soup = BeautifulSoup(html, "html.parser")
    title = (soup.title.get_text() if soup.title else "").strip()
    og = soup.find("meta", property="og:image")
    for t in soup.select("header, footer, nav, .elementor-location-header, .elementor-location-footer"):
        t.decompose()
    images = []
    if og and og.get("content"):
        images.append(og["content"])
    for img in soup.find_all("img"):
        src = img.get("data-src") or img.get("src") or ""
        if src.startswith("http") and "/wp-content/uploads/" in src:
            images.append(src)
    seen, uniq = set(), []
    for i in images:
        if i not in seen:
            seen.add(i)
            uniq.append(i)
    return title, clean_text(str(soup.body or soup)), uniq


# ---------------------------------------------------------------- images
def choose_image(candidates: list[str], skip_words: list[str], blog_images: set[str],
                 last_used: str | None) -> str | None:
    good = []
    for u in candidates:
        low = u.lower()
        if any(w.lower() in low for w in skip_words):
            continue
        if base_image_name(u) in blog_images:  # blog cards shown on product pages
            continue
        if low.endswith((".svg", ".gif")):
            continue
        good.append(u)
    if not good:
        return None
    for u in good:
        if base_image_name(u) != (last_used or ""):
            return u
    return good[0]


def prepare_image(url: str, slug: str) -> dict:
    """Image ko GMB-ready banao. JPG/PNG theek hai to website ka URL hi use hoga,
    warna JPG mein badal kar post-images/ mein save hoga (repo se serve hoga)."""
    r = get(url)
    data = r.content
    img = Image.open(io.BytesIO(data))
    fmt = (img.format or "").upper()
    w, h = img.size
    if w < 250 or h < 250:
        raise ValueError(f"Image bahut chhoti hai ({w}x{h}): {url}")
    if fmt in ("JPEG", "PNG") and 10_240 <= len(data) <= 5_000_000:
        return {"source": url, "public_url": url, "hosted_file": None, "size": f"{w}x{h}"}
    img = img.convert("RGB")
    if w > 1600:
        img = img.resize((1600, round(h * 1600 / w)))
    IMG_DIR.mkdir(exist_ok=True)
    out = IMG_DIR / f"{today_ist().isoformat()}-{slug}.jpg"
    img.save(out, "JPEG", quality=88)
    repo = os.environ.get("GITHUB_REPOSITORY", "OWNER/REPO")
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    public = f"https://raw.githubusercontent.com/{repo}/{branch}/post-images/{out.name}"
    return {"source": url, "public_url": public, "hosted_file": str(out.relative_to(ROOT)),
            "size": f"{img.size[0]}x{img.size[1]}"}


# ---------------------------------------------------------------- content bank
BANK_PRODUCTS = ROOT / "bank_products.yaml"
BANK_BLOGS = ROOT / "bank_blogs.yaml"

PRICE_RE = re.compile(r"(₹\s?\d|\brs\.?\s?\d|\binr\s?\d|\d[\d,.]*\s?(lakh|lac|crore)\b)", re.I)
PHONE_RE = re.compile(r"(\+?91[\s-]?)?\b\d{5}[\s-]?\d{5}\b|\b\d{10}\b")
URL_RE = re.compile(r"https?://|www\.", re.I)

CTA_LEARN_PRODUCT = "Tap 'Learn more' to see the full details on our website."
CTA_CALL = "Tap 'Call now' to talk to our team."
CTA_LEARN_BLOG = "Tap 'Learn more' to read the full guide."


def load_bank(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}


def check_post(text: str, must_have: list[str], allow_prices: bool) -> list[str]:
    errs = []
    norm = lambda x: x.lower().replace("\u2019", "'").replace("\u2018", "'").replace("\u2013", "-")
    low = norm(text)
    for m in must_have:
        if norm(m) not in low:
            errs.append(f'"{m}" description mein nahi hai')
    if len(text) > MAX_SUMMARY:
        errs.append(f"{len(text)} characters hai, limit {MAX_SUMMARY}")
    if PHONE_RE.search(text):
        errs.append("phone number hai")
    if URL_RE.search(text):
        errs.append("URL hai")
    if not allow_prices and PRICE_RE.search(text):
        errs.append("price hai")
    return errs


def finish(text: str, cta: str) -> str:
    return text.strip() + "\n\n" + cta


def auto_blog_text(title: str, opening: str, allow_prices: bool, limit: int = 900) -> str:
    """Bank mein na ho aise naye blog ke liye: title + starting answer ke sentences."""
    sentences = re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", opening).strip())
    keep, size = [], 0
    for s in sentences:
        if PHONE_RE.search(s) or URL_RE.search(s) or (not allow_prices and PRICE_RE.search(s)):
            continue
        if size + len(s) > limit and keep:
            break
        keep.append(s)
        size += len(s) + 1
    return title + "\n\n" + re.sub(r"\s+([,.;:!?])", r"\1", " ".join(keep))


# ---------------------------------------------------------------- selection
class NoImage(Exception):
    pass


def build_product(cfg: dict, state: dict, blog_images: set[str], bank: dict) -> dict:
    """Agla product. Jis page par photo nahi milti use skip karke agla product leta hai."""
    products = cfg["products"]
    start = state["product_index"] % len(products)
    skipped = []
    for step in range(len(products)):
        idx = (start + step) % len(products)
        try:
            post = build_one_product(cfg, state, blog_images, bank, idx)
            post["skipped"] = skipped
            for u in skipped:
                print(f"DHYAN DO: {u} par koi photo nahi mili, isliye ye product skip hua.")
            return post
        except NoImage:
            skipped.append(products[idx]["url"])
    raise RuntimeError("Kisi bhi product page par photo nahi mili")


def build_one_product(cfg: dict, state: dict, blog_images: set[str], bank: dict, idx: int) -> dict:
    products = cfg["products"]
    url = products[idx]["url"]
    entries = bank.get(url)
    if not entries:
        raise RuntimeError(f"bank_products.yaml mein {url} ki koi post nahi hai")
    n = state["page_post_counts"].get(url, 0)
    entry = entries[n % len(entries)]
    keyword = entry["keyword"]
    button = state.get("product_button_next", "LEARN_MORE")
    summary = finish(entry["text"], CTA_LEARN_PRODUCT if button == "LEARN_MORE" else CTA_CALL)
    errs = check_post(summary, [keyword], cfg.get("allow_prices", False))
    if errs:
        raise RuntimeError(f"{url} ki post #{n % len(entries) + 1} galat hai: " + "; ".join(errs))

    title, _, images = page_main(url)
    img_url = products[idx].get("image") or choose_image(
        images, cfg.get("skip_images", []), blog_images, state["page_last_image"].get(url))
    if not img_url:
        raise NoImage(url)
    slug = urlparse(url).path.strip("/").replace("/", "-") or "home"
    return {"type": "product", "url": url, "page_title": title, "keyword": keyword,
            "button": button, "summary": summary, "image_source": img_url, "slug": slug,
            "product_index": idx, "source": f"bank #{n % len(entries) + 1}"}


def build_blog(cfg: dict, state: dict, blogs: list[dict], bank: dict) -> dict:
    skip = set(cfg.get("skip_blogs", []))
    blogs = [b for b in blogs if b["url"] not in skip]
    posted = set(state["blogs_posted"])
    todo = [b for b in blogs if b["url"] not in posted]
    reset = False
    if not todo:  # saare blogs ho gaye: naya round, phir se sabse naye se
        todo, reset = blogs, True
    b = todo[0]
    allow_prices = cfg.get("allow_prices", False)
    entry = bank.get(b["url"])
    if entry:
        keyword, body, source = entry["keyword"], entry["text"], "bank"
    else:  # naya blog: title + starting answer (keyword usi mein hota hai)
        keyword, body, source = "", auto_blog_text(b["title"], blog_opening(b["html"]), allow_prices), "auto"
    summary = finish(body, CTA_LEARN_BLOG)
    must = [b["title"]] + ([keyword] if keyword else [])
    errs = check_post(summary, must, allow_prices)
    if errs:
        raise RuntimeError(f"{b['url']} ki post galat hai: " + "; ".join(errs))

    img = b["featured"]
    if not img:
        imgs = [i.get("src") for i in BeautifulSoup(b["html"], "html.parser").find_all("img")]
        img = next((i for i in imgs if i and i.startswith("http")), None)
    if not img:
        raise RuntimeError(f"{b['url']} par koi image nahi mili")
    return {"type": "blog", "url": b["url"], "page_title": b["title"],
            "keyword": keyword or "(starting answer)", "button": "LEARN_MORE", "summary": summary,
            "image_source": img, "slug": Path(urlparse(b["url"]).path).name or str(b["id"]),
            "blog_published": b["date"], "blog_round_reset": reset, "source": source}


def cmd_prepare(args) -> int:
    cfg, state = load_config(), load_state()
    if PENDING_FILE.exists() and not args.preview:
        print("pending.json pehle se hai (pichhli post publish nahi hui). 'publish' wahi post dobara try karega.")
        return 0
    last = state["last_post_date"]
    gap = cfg.get("days_between_posts", 2)
    if last and not args.force and not args.preview:
        days = (today_ist() - datetime.fromisoformat(last).date()).days
        if days < gap:
            print(f"Aaj post ka din nahi hai (pichhli post {last}, {days} din pehle). Skip.")
            return 0

    kind = state.get("next_type") or cfg.get("start_with", "product")
    blogs = fetch_blogs(cfg["site"].rstrip("/"))
    blog_images = {base_image_name(b["featured"]) for b in blogs if b["featured"]}
    post = build_product(cfg, state, blog_images, load_bank(BANK_PRODUCTS)) if kind == "product" \
        else build_blog(cfg, state, blogs, load_bank(BANK_BLOGS))

    if args.preview:
        post["image_public_url"] = "(preview: image convert nahi ki)"
    else:
        img = prepare_image(post["image_source"], post["slug"])
        post["image_public_url"] = img["public_url"]
        post["image_hosted_file"] = img["hosted_file"]
        post["prepared_at"] = datetime.now(IST).isoformat(timespec="seconds")
        save_json(PENDING_FILE, post)

    print(f"\n=== {post['type'].upper()} post ===")
    print("Page   :", post["url"])
    print("Keyword:", post["keyword"], "|", post["source"])
    print("Button :", post["button"], "->", post["url"] if post["button"] == "LEARN_MORE" else "profile phone")
    print("Image  :", post["image_source"])
    print("Chars  :", len(post["summary"]))
    print("-" * 60)
    print(post["summary"])
    print("-" * 60)
    return 0


# ---------------------------------------------------------------- publishing
def short_title(post: dict, limit: int = 58) -> str:
    """Make ke 'Title' field ke liye: blog ka title, ya product page ka naam (58 char tak)."""
    t = post.get("page_title") or ""
    if post["type"] == "product":
        t = re.split(r"\s[|\u2013-]\s", t)[0]
    t = re.sub(r"\s+", " ", t).strip() or "Veer Elevator Solution"
    if len(t) > limit:
        m = re.match(r"^(.{10,%d}?[?:])" % limit, t)  # pehle ':' ya '?' tak
        t = m.group(1).rstrip(":") if m else t[:limit].rsplit(" ", 1)[0].rstrip(" :,-")
        stop = {"for", "your", "a", "an", "the", "and", "of", "to", "in", "are", "with", "is", "when"}
        words = t.split()
        while len(words) > 3 and words[-1].lower() in stop:
            words.pop()
        t = " ".join(words)
    return t


def cmd_publish(args) -> int:
    """Taiyar post Make.com webhook ko bhejo; Make use GMB par daalta hai."""
    if not PENDING_FILE.exists():
        print("Publish karne ke liye koi post nahi (pending.json nahi hai).")
        return 0
    post = json.loads(PENDING_FILE.read_text(encoding="utf-8"))
    payload = {
        "type": post["type"],                       # product / blog
        "title": short_title(post),                 # Make ka "Title" field
        "summary": post["summary"],                 # post ka text
        "action": "LEARN_MORE" if post["button"] == "LEARN_MORE" else "CALL",
        "action_url": post["url"] if post["button"] == "LEARN_MORE" else "",
        "image_url": post["image_public_url"],
        "page_url": post["url"],
        "keyword": post["keyword"],
    }
    r = requests.post(os.environ["MAKE_WEBHOOK_URL"], json=payload, timeout=120)
    body = r.text.strip()
    if r.status_code >= 300:
        print("Make ne post reject ki:", r.status_code, body)
        return 1
    try:
        result = r.json()
    except ValueError:
        result = {}
    if body == "Accepted":
        # Make scenario mein "Webhook response" module nahi hai: post chali gayi par
        # GMB ka result pata nahi. Duplicate se bachne ke liye ise success maan rahe hain.
        print("Make ne post le li (result confirm nahi). Make mein 'Webhook response' module jodna.")
        result = {"ok": True, "post": "unconfirmed"}
    if not result.get("ok"):
        print("Make se GMB par post nahi hui:", r.status_code, body)
        return 1
    print("Post ho gayi:", result.get("post", ""))

    # state update
    cfg, state = load_config(), load_state()
    state["last_post_date"] = today_ist().isoformat()
    state["page_post_counts"][post["url"]] = state["page_post_counts"].get(post["url"], 0) + 1
    if post["type"] == "product":
        state["product_index"] = (post["product_index"] + 1) % len(cfg["products"])
        state["product_button_next"] = "CALL" if post["button"] == "LEARN_MORE" else "LEARN_MORE"
        state["page_last_image"][post["url"]] = base_image_name(post["image_source"])
        state["next_type"] = "blog"
    else:
        if post.get("blog_round_reset"):
            state["blogs_posted"] = []
        state["blogs_posted"].append(post["url"])
        state["next_type"] = "product"
    save_json(STATE_FILE, state)

    new_log = not LOG_FILE.exists()
    with LOG_FILE.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new_log:
            w.writerow(["date", "type", "url", "keyword", "button", "image", "gmb_post"])
        w.writerow([today_ist().isoformat(), post["type"], post["url"], post["keyword"],
                    post["button"], post["image_source"], result.get("post", "")])
    PENDING_FILE.unlink()
    return 0


def cmd_check(args) -> int:
    """Content bank ki har post rules ke against check karo."""
    cfg = load_config()
    allow = cfg.get("allow_prices", False)
    bp, bb = load_bank(BANK_PRODUCTS), load_bank(BANK_BLOGS)
    problems, ok = [], 0
    for p in cfg["products"]:
        entries = bp.get(p["url"]) or []
        if not entries:
            problems.append(f"{p['url']}: koi post nahi")
        for i, e in enumerate(entries, 1):
            for cta in (CTA_LEARN_PRODUCT, CTA_CALL):
                errs = check_post(finish(e["text"], cta), [e["keyword"]], allow)
                if errs:
                    problems.append(f"{p['url']} #{i}: " + "; ".join(errs))
                    break
            else:
                ok += 1
    blogs = fetch_blogs(cfg["site"].rstrip("/"))
    skip = set(cfg.get("skip_blogs", []))
    auto = []
    for b in blogs:
        if b["url"] in skip:
            continue
        e = bb.get(b["url"])
        if not e:
            auto.append(b["url"])
            text = finish(auto_blog_text(b["title"], blog_opening(b["html"]), allow), CTA_LEARN_BLOG)
            errs = check_post(text, [b["title"]], allow)
        else:
            errs = check_post(finish(e["text"], CTA_LEARN_BLOG), [b["title"], e["keyword"]], allow)
            ok += 0 if errs else 1
        if errs:
            problems.append(f"{b['url']}: " + "; ".join(errs))
    live = {b["url"] for b in blogs}
    for u in bb:
        if u not in live:
            problems.append(f"{u}: bank mein hai par website par ye blog nahi mila")
    print(f"Theek posts: {ok}")
    print(f"Bank ke bina (auto title + starting answer): {len(auto)}")
    for u in auto:
        print("  ", u)
    print(f"Skip kiye blogs: {len(skip)}")
    if problems:
        print(f"\nGalat posts: {len(problems)}")
        for x in problems:
            print("  -", x)
        return 1
    print("Sab posts rules pass karti hain.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["prepare", "publish", "preview", "check"])
    ap.add_argument("--force", action="store_true", help="din ka gap ignore karo")
    args = ap.parse_args()
    args.preview = args.command == "preview"
    if args.command == "check":
        return cmd_check(args)
    if args.command in ("prepare", "preview"):
        return cmd_prepare(args)
    return cmd_publish(args)


if __name__ == "__main__":
    sys.exit(main())
