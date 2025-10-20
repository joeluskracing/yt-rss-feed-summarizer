# at the very top of app.py, before any HTTPS calls
import truststore
truststore.inject_into_ssl()
# add near the top
import ssl, certifi, httpx, feedparser, logging, base64
from fastapi import Query
SSL_CTX = ssl.create_default_context(cafile=certifi.where())
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
log = logging.getLogger("rsscc")

async def fetch_feed_bytes(url: str) -> bytes:
    async with httpx.AsyncClient(
        headers={"User-Agent": UA, "Accept": "application/atom+xml,text/xml,*/*"},
        follow_redirects=True, timeout=20, verify=SSL_CTX
    ) as client:
        r = await client.get(url)
        # If we got bounced to a filter/login page, surface a helpful error:
        if "securly.com" in str(r.url) or "login.microsoftonline.com" in str(r.url):
            raise RuntimeError("Blocked by Securly/SSO – use a proxy feed, unfiltered network, or allowlist.")
        r.raise_for_status()
        ct = r.headers.get("content-type","").lower()
        if "xml" not in ct and "atom" not in ct and "rss" not in ct:
            # Many proxies return HTML; help debug:
            snippet = r.text[:200].replace("\n"," ")
            raise RuntimeError(f"Unexpected content-type ({ct}). First bytes: {snippet}")
        return r.content

import os, re, datetime
from urllib.parse import urlparse, parse_qs
from typing import Optional
import feedparser
from fastapi import FastAPI, Request, Query
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
import logging
import httpx
from diskcache import Cache
import logging
from fastapi.responses import HTMLResponse, Response
import httpx
import feedparser
# top of app.py
import ssl, certifi, httpx, feedparser
from fastapi.responses import JSONResponse
from hashlib import blake2b
from youtube_transcript_api import YouTubeTranscriptApi, TranscriptsDisabled, NoTranscriptFound
import requests, certifi

sess = requests.Session()
sess.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Encoding": "gzip, deflate",
})
sess.verify = certifi.where()  # ensure proper CA bundle

# Recreate the API with this session:
from youtube_transcript_api import YouTubeTranscriptApi
ytt_api = YouTubeTranscriptApi(http_client=sess)

ytt_api = YouTubeTranscriptApi()  # reuse one instance
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

SSL_CTX = ssl.create_default_context(cafile=certifi.where())

async def fetch_feed_bytes(url: str) -> bytes:
    async with httpx.AsyncClient(
        headers={"User-Agent": UA, "Accept": "application/atom+xml,text/xml,*/*"},
        follow_redirects=True, timeout=20, verify=SSL_CTX
    ) as client:
        r = await client.get(url)
        r.raise_for_status()
        return r.content

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

async def fetch_feed_bytes(url: str) -> bytes:
    async with httpx.AsyncClient(
        headers={"User-Agent": UA, "Accept": "application/atom+xml,text/xml,*/*"},
        follow_redirects=True, timeout=20
    ) as client:
        r = await client.get(url)
        r.raise_for_status()
        return r.content
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("rsscc")

APP_TITLE = "RSS → YouTube CC Summarizer"
TEMPLATE_DIR = "templates"
os.makedirs(TEMPLATE_DIR, exist_ok=True)
cache = Cache(".cache")

# ---- LLM backends -----------------------------------------------------------
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434/api/generate")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

PROMPT = (
    "Summarize the following YouTube transcript in 5–8 bullet points. "
    "Focus on concrete takeaways, numbers, names, and any calls to action. "
    "Avoid fluff.\n\n---\n{transcript}\n---"
)
OLLAMA_URL = "http://localhost:11434/api/generate"

def _cache_key(prefix: str, model: str, text: str) -> str:
    h = blake2b(text.encode("utf-8"), digest_size=16).hexdigest()
    return f"{prefix}:{model}:{h}"

async def summarize_text(text: str, model: str = "ollama/llama3.1:8b") -> str:
    # define chunk BEFORE using it
    chunk = text[:8000] if text else ""   # keep it snappy; adjust if you like

    # simple cache (optional)
    key = _cache_key("sum", model, chunk)
    cached = cache.get(key)
    if cached is not None:
        return cached

    try:
        if model.startswith("ollama/"):
            m = model.split("/", 1)[1]  # e.g., "llama3.1:8b"
            payload = {
                "model": m,
                "prompt": PROMPT.format(transcript=chunk),
                "stream": False,
                "options": {
                    "num_predict": 256,
                    "temperature": 0.2,
                },
            }
            async with httpx.AsyncClient(timeout=httpx.Timeout(300)) as client:
                r = await client.post(OLLAMA_URL, json=payload)
                r.raise_for_status()
                out = (r.json().get("response") or "").strip()
        else:
            # Example: OpenAI path if you pass model="gpt-4o-mini"
            import openai
            resp = await openai.ChatCompletion.acreate(
                model=model,
                messages=[{"role": "user", "content": PROMPT.format(transcript=chunk)}],
                temperature=0.2,
                max_tokens=320,
            )
            out = resp.choices[0].message.content.strip()

    except httpx.ReadTimeout:
        out = "⚠️ Local model timed out. Try a smaller model or shorten transcript."
    except Exception as e:
        out = f"⚠️ Summarization error: {e}"

    cache.set(key, out, expire=60 * 60 * 24 * 7)
    return out

# ---- Transcript helpers -----------------------------------------------------
def youtube_id_from_url(url: str) -> Optional[str]:
    u = urlparse(url)
    if u.hostname in ("youtu.be",):
        return u.path.lstrip("/")
    if "youtube.com" in (u.hostname or ""):
        qs = parse_qs(u.query)
        if "v" in qs:
            return qs["v"][0]
        # handle /shorts/ID
        m = re.search(r"/shorts/([A-Za-z0-9_-]{5,})", u.path or "")
        if m:
            return m.group(1)
    return None


def get_transcript_text(video_id: str):
    try:
        log.info(f"[CC] probing {video_id}")
        tlist = ytt_api.list(video_id)

        # Show what's available
        try:
            langs = [f"{t.language_code}({'gen' if t.is_generated else 'man'})" for t in tlist]
            log.info(f"[CC] Available for {video_id}: {langs}")
        except Exception:
            pass

        def _fetch_text(tr):
            # one-shot fetch with a tiny retry
            try:
                fetched = tr.fetch()
            except Exception as e:
                log.warning(f"[CC] fetch() failed for {video_id} {tr.language_code} "
                            f"({'gen' if tr.is_generated else 'man'}): {type(e).__name__}: {e}")
                try:
                    fetched = tr.fetch()  # retry once
                except Exception as e2:
                    log.warning(f"[CC] retry fetch() failed for {video_id} {tr.language_code}: {type(e2).__name__}: {e2}")
                    return ""
            return " ".join(s.text for s in fetched if getattr(s, "text", "").strip())

        # 1) Manual EN
        try:
            tr = tlist.find_manually_created_transcript(["en", "en-US", "en-GB"])
            text = _fetch_text(tr)
            if text.strip():
                return text
        except Exception:
            pass

        # 2) Auto EN
        try:
            tr = tlist.find_generated_transcript(["en", "en-US", "en-GB"])
            text = _fetch_text(tr)
            if text.strip():
                return text
        except Exception as e:
            log.debug(f"[CC] find_generated_transcript EN failed for {video_id}: {type(e).__name__}: {e}")

        # 3) Any transcript (then translate if possible)
        for tr in tlist:
            text = _fetch_text(tr)
            if text.strip():
                if tr.language_code not in ("en", "en-US", "en-GB") and tr.is_translatable:
                    try:
                        fetched_en = tr.translate("en").fetch()
                        text_en = " ".join(s.text for s in fetched_en if getattr(s, "text", "").strip())
                        if text_en.strip():
                            return text_en
                    except Exception as e:
                        log.warning(f"[CC] translate('en') failed for {video_id} from {tr.language_code}: {type(e).__name__}: {e}")
                return text

        log.info(f"[CC] No usable transcript for {video_id}")
        return None

    except TranscriptsDisabled:
        log.info(f"[CC] Transcripts disabled for {video_id}")
        return None
    except NoTranscriptFound:
        log.info(f"[CC] NoTranscriptFound for {video_id}")
        return None
    except Exception as e:
        log.exception(f"[CC] Error for {video_id}: {e}")
        return None




# ---- Web app ----------------------------------------------------------------
env = Environment(loader=FileSystemLoader(TEMPLATE_DIR),
                  autoescape=select_autoescape(["html", "xml"]))
app = FastAPI(title=APP_TITLE)
from fastapi.responses import JSONResponse

@app.get("/probe")
def probe(vid: str):
    try:
        tlist = ytt_api.list(vid)  # TranscriptList
        available = []
        for t in tlist:
            available.append({
                "language": t.language,
                "language_code": t.language_code,
                "is_generated": t.is_generated,
                "is_translatable": t.is_translatable,
                # FIX: objects, not dicts
                "translation_languages": [
                    tl.language_code for tl in t.translation_languages
                ],
            })
        return JSONResponse({"video_id": vid, "available": available})
    except TranscriptsDisabled:
        return JSONResponse({"video_id": vid, "error": "Transcripts disabled"}, status_code=404)
    except NoTranscriptFound:
        return JSONResponse({"video_id": vid, "error": "No transcript found"}, status_code=404)
    except Exception as e:
        return JSONResponse({"video_id": vid, "error": repr(e)}, status_code=500)
@app.get("/clear-cache")
def clear_cache():
    try:
        cache.clear()
        return JSONResponse({"ok": True, "message": "cache cleared"})
    except Exception as e:
        return JSONResponse({"ok": False, "error": repr(e)}, status_code=500)        
@app.get("/", response_class=HTMLResponse)
async def home(
    feed: Optional[str] = Query(None, description="RSS/Atom feed URL"),
    model: str = Query("ollama/llama3.1:8b"),
    refresh: int = Query(0, description="Set to 1 to bypass cache"),
):

    tpl = env.get_template("index.html")

    log.info(f"Fetching feed: {feed}")
    parsed = cache.get(("feed", feed))
    if not parsed:
        try:
            data = await fetch_feed_bytes(feed)
            parsed = feedparser.parse(data)
            cache.set(("feed", feed), parsed, expire=300)
        except Exception as e:
            log.exception("Feed fetch/parse failed")
            tpl = env.get_template("index.html")
            return tpl.render(title=APP_TITLE, feed=feed, items=[],
                            now=datetime.datetime.utcnow(),
                            debug={"error": f"fetch/parse error: {e}"})
    # helpful diagnostics
    status = getattr(parsed, "status", None)
    bozo = getattr(parsed, "bozo", None)
    log.info(f"Feed parsed. status={status} bozo={bozo} entries={len(getattr(parsed,'entries',[]))}")
    entries = getattr(parsed, "entries", [])
    items = []
    for idx, e in enumerate(entries[:25]):
        link = getattr(e, "link", "")
        title = getattr(e, "title", "Untitled")
        vid = youtube_id_from_url(link)
        log.info(f"[{idx}] {title} | link={link} | vid={vid}")

        summary = None
        transcript = None
        if vid:
            ckey = ("video", vid, model)
            cached = cache.get(ckey)

            # If refresh requested, or cache contains only empties, treat as cache miss
            if refresh or not cached or (cached and not any(cached)):
                cached = None

            if cached:
                transcript, summary = cached
                log.info(f"[cache] hit for {vid} (has_cc={bool(transcript)})")
            else:
                try:
                    transcript = get_transcript_text(vid)
                    if transcript:
                        trimmed = transcript[:20000]
                        summary = await summarize_text(trimmed, model=model)
                    # Only cache when we actually have something to keep
                    if transcript or summary:
                        cache.set(ckey, (transcript, summary), expire=60*60*24*30)
                    else:
                        log.info(f"[cache] not storing empty result for {vid}")
                except Exception as ex:
                    log.exception(f"Summarization/transcript failed for video {vid}: {ex}")
                    # don't cache failures
                    transcript, summary = None, None


        items.append({
            "title": title,
            "link": link,
            "published": getattr(e, "published", ""),
            "summary": summary,
            "has_cc": bool(transcript),
            "thumb": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else None,
        })

    return tpl.render(title=APP_TITLE, feed=feed, items=items, now=datetime.datetime.utcnow(),
                      debug={"entries": len(entries), "rendered": len(items)})

@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)
    
# static minimal CSS (optional)
app.mount("/static", StaticFiles(directory="static"), name="static")
