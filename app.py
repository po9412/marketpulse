"""
MarketPulse - 실시간 경제·증권 뉴스 대시보드
Flask 백엔드 서버

실행 방법:
    python app.py
브라우저에서 http://localhost:5000 접속
"""

import json
import time
import threading
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.request import urlopen, Request
from urllib.error import URLError, HTTPError
from urllib.parse import urlparse, quote
from html import unescape
import re

from flask import Flask, render_template, jsonify, Response

app = Flask(__name__)

# ────────────────────────────────────────────────────────────
#  RSS 피드 소스 목록
# ────────────────────────────────────────────────────────────
RSS_SOURCES = [
    # ── 네이버 금융 뉴스 ──
    {
        "id": "naver_finance",
        "name": "네이버 금융",
        "source_key": "naver",
        "url": "https://finance.naver.com/news/news_list.naver?mode=LSS2D&section_id=101&section_id2=258",
        "rss": "https://rss.blog.naver.com/rss",   # fallback용
        "direct_rss": "https://www.hankyung.com/feed/economy",
        "site_url": "https://finance.naver.com/news/",
        "category": "stock",
    },
    # ── 다음 금융 / 연합뉴스 ──
    {
        "id": "yonhap_economy",
        "name": "연합뉴스 경제",
        "source_key": "yonhap",
        "direct_rss": "https://www.yonhapnewstv.co.kr/browse/feed/",
        "site_url": "https://www.yna.co.kr/economy",
        "category": "macro",
    },
    # ── 한국경제 ──
    {
        "id": "hankyung",
        "name": "한국경제",
        "source_key": "hankyung",
        "direct_rss": "https://www.hankyung.com/feed/economy",
        "site_url": "https://www.hankyung.com/economy",
        "category": "macro",
    },
    # ── 머니투데이 ──
    {
        "id": "moneytoday",
        "name": "머니투데이",
        "source_key": "moneytoday",
        "direct_rss": "https://rss.mt.co.kr/mt_news_economy.xml",
        "site_url": "https://www.mt.co.kr",
        "category": "stock",
    },
    # ── 매일경제 ──
    {
        "id": "mk",
        "name": "매일경제",
        "source_key": "mk",
        "direct_rss": "https://www.mk.co.kr/rss/30000001/",
        "site_url": "https://www.mk.co.kr",
        "category": "stock",
    },
    # ── 인베스팅닷컴 (글로벌) ──
    {
        "id": "investing",
        "name": "인베스팅",
        "source_key": "investing",
        "direct_rss": "https://kr.investing.com/rss/news.rss",
        "site_url": "https://kr.investing.com/news/stock-market-news",
        "category": "global",
    },
    # ── Bloomberg (영문) ──
    {
        "id": "bloomberg",
        "name": "Bloomberg",
        "source_key": "bloomberg",
        "direct_rss": "https://feeds.bloomberg.com/markets/news.rss",
        "site_url": "https://www.bloomberg.com/markets",
        "category": "global",
    },
    # ── 구글 파이낸스 대체 (Yahoo Finance RSS) ──
    {
        "id": "google_finance",
        "name": "구글파이낸스",
        "source_key": "google",
        "direct_rss": "https://finance.yahoo.com/rss/",
        "site_url": "https://www.google.com/finance/news",
        "category": "global",
    },
]

# ────────────────────────────────────────────────────────────
#  카테고리 키워드 자동 분류
# ────────────────────────────────────────────────────────────
CATEGORY_KEYWORDS = {
    "crypto":      ["비트코인", "이더리움", "암호화폐", "가상자산", "BTC", "ETH", "코인", "블록체인", "NFT", "DeFi"],
    "fx":          ["환율", "원달러", "달러", "엔화", "위안", "유로", "외환", "FX", "원/달러"],
    "commodity":   ["원유", "WTI", "브렌트", "금값", "은값", "구리", "원자재", "천연가스", "OPEC"],
    "real-estate": ["부동산", "아파트", "전세", "청약", "주택", "분양", "재건축", "재개발", "공시가"],
    "macro":       ["금리", "GDP", "인플레이션", "CPI", "Fed", "한국은행", "기준금리", "경제성장", "무역수지", "수출입"],
    "global":      ["미국", "중국", "일본", "유럽", "Fed", "BOJ", "ECB", "나스닥", "S&P", "다우"],
    "stock":       ["주식", "코스피", "코스닥", "삼성전자", "반도체", "배당", "공매도", "ETF", "펀드", "상장"],
}

def classify_category(title: str, summary: str, default_cat: str) -> str:
    text = (title + " " + summary).upper()
    for cat, keywords in CATEGORY_KEYWORDS.items():
        for kw in keywords:
            if kw.upper() in text:
                return cat
    return default_cat

# ────────────────────────────────────────────────────────────
#  영향도 판단
# ────────────────────────────────────────────────────────────
HIGH_IMPACT_KEYWORDS = [
    "금리 인상", "금리 인하", "기준금리", "Fed", "긴급", "급등", "급락",
    "서킷브레이커", "파산", "디폴트", "전쟁", "제재", "위기", "폭락", "폭등"
]
MID_IMPACT_KEYWORDS = [
    "실적", "영업이익", "매출", "전망", "주가", "환율", "CPI", "GDP",
    "무역", "관세", "M&A", "인수", "합병", "IPO", "상장"
]

def classify_impact(title: str) -> str:
    for kw in HIGH_IMPACT_KEYWORDS:
        if kw in title:
            return "high"
    for kw in MID_IMPACT_KEYWORDS:
        if kw in title:
            return "mid"
    return "low"

# ────────────────────────────────────────────────────────────
#  HTML 태그 제거 유틸
# ────────────────────────────────────────────────────────────
def strip_html(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:200]

# ────────────────────────────────────────────────────────────
#  RSS 파서 (feedparser 없이 직접 구현)
# ────────────────────────────────────────────────────────────
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
}

def fetch_rss(url: str, timeout: int = 8) -> list[dict]:
    """RSS XML을 가져와서 뉴스 항목 리스트 반환"""
    items = []
    try:
        req = Request(url, headers=HEADERS)
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read()

        # 인코딩 감지
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError:
            content = raw.decode("euc-kr", errors="replace")

        # XML 네임스페이스 제거 (파싱 편의)
        content = re.sub(r' xmlns[^"]*"[^"]*"', "", content)
        content = re.sub(r"<\?xml[^>]*\?>", "", content)

        root = ET.fromstring(content)

        # RSS 2.0 / Atom 모두 지원
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entries = root.findall(".//item") or root.findall(".//entry")

        for entry in entries[:20]:
            def g(tag):
                el = entry.find(tag)
                return el.text if el is not None and el.text else ""

            title   = strip_html(g("title"))
            link    = g("link") or g("url") or ""
            if not link:
                link_el = entry.find("link")
                if link_el is not None:
                    link = link_el.get("href", "")
            summary = strip_html(g("description") or g("summary") or g("content"))
            pub     = g("pubDate") or g("published") or g("updated") or ""

            if title:
                items.append({
                    "title":   title,
                    "link":    link,
                    "summary": summary,
                    "pubDate": pub,
                })

    except (URLError, HTTPError, ET.ParseError, Exception):
        pass

    return items

# ────────────────────────────────────────────────────────────
#  뉴스 캐시
# ────────────────────────────────────────────────────────────
news_cache: list[dict] = []
cache_lock = threading.Lock()
last_fetch_time: float = 0
CACHE_TTL = 300  # 5분

def _make_news_item(raw: dict, source: dict, idx: int) -> dict:
    title   = raw.get("title", "")
    summary = raw.get("summary", "")
    return {
        "id":       f"{source['id']}_{idx}",
        "source":   source["source_key"],
        "source_name": source["name"],
        "category": classify_category(title, summary, source.get("category", "stock")),
        "impact":   classify_impact(title),
        "title":    title,
        "summary":  summary or "기사를 클릭하여 전문을 확인하세요.",
        "url":      raw.get("link") or source.get("site_url", "#"),
        "pubDate":  raw.get("pubDate", ""),
        "time":     format_time(raw.get("pubDate", "")),
        "isNew":    is_new(raw.get("pubDate", "")),
        "tags":     [],
    }

def format_time(pub: str) -> str:
    if not pub:
        return "방금 전"
    now = datetime.now()
    # 간단 파싱: 분 단위 차이
    fmts = [
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S GMT",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%SZ",
    ]
    dt = None
    for fmt in fmts:
        try:
            dt = datetime.strptime(pub.strip(), fmt)
            if dt.tzinfo:
                dt = dt.replace(tzinfo=None)
            break
        except ValueError:
            continue
    if not dt:
        return "방금 전"
    diff = int((now - dt).total_seconds())
    if diff < 60:    return "방금 전"
    if diff < 3600:  return f"{diff//60}분 전"
    if diff < 86400: return f"{diff//3600}시간 {(diff%3600)//60}분 전"
    return f"{diff//86400}일 전"

def is_new(pub: str) -> bool:
    if not pub:
        return True
    fmts = [
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S GMT",
        "%Y-%m-%dT%H:%M:%S%z",
    ]
    for fmt in fmts:
        try:
            dt = datetime.strptime(pub.strip(), fmt)
            if dt.tzinfo:
                dt = dt.replace(tzinfo=None)
            return (datetime.now() - dt).total_seconds() < 1800
        except ValueError:
            continue
    return False

def fetch_all_news(force: bool = False) -> list[dict]:
    global news_cache, last_fetch_time

    with cache_lock:
        if not force and time.time() - last_fetch_time < CACHE_TTL and news_cache:
            return news_cache

    all_items = []
    threads = []
    results = {}

    def worker(src):
        rss_url = src.get("direct_rss", "")
        if not rss_url:
            return
        raw_items = fetch_rss(rss_url)
        results[src["id"]] = [_make_news_item(r, src, i) for i, r in enumerate(raw_items)]

    for src in RSS_SOURCES:
        t = threading.Thread(target=worker, args=(src,), daemon=True)
        threads.append(t)
        t.start()

    for t in threads:
        t.join(timeout=12)

    for src in RSS_SOURCES:
        all_items.extend(results.get(src["id"], []))

    # 중복 제거 (제목 기준)
    seen_titles = set()
    unique = []
    for item in all_items:
        key = item["title"][:30]
        if key not in seen_titles:
            seen_titles.add(key)
            unique.append(item)

    # 최신순 정렬 (pubDate 없으면 소스 순서)
    unique.sort(key=lambda x: x.get("pubDate", ""), reverse=True)

    with cache_lock:
        news_cache = unique or _fallback_news()
        last_fetch_time = time.time()

    return news_cache

def _fallback_news() -> list[dict]:
    """네트워크 오류 시 샘플 뉴스 반환"""
    return [
        {
            "id": "fallback_1", "source": "naver", "source_name": "네이버 금융",
            "category": "stock", "impact": "high", "isNew": True,
            "title": "⚠️ 뉴스 로딩 중 — 인터넷 연결을 확인해 주세요",
            "summary": "RSS 피드를 불러오는 데 실패했습니다. 인터넷 연결을 확인하고 새로고침을 눌러주세요.",
            "url": "https://finance.naver.com/news/",
            "pubDate": "", "time": "방금 전", "tags": [],
        },
        {
            "id": "fallback_2", "source": "hankyung", "source_name": "한국경제",
            "category": "macro", "impact": "mid", "isNew": False,
            "title": "📡 실시간 뉴스 수집 대기 중...",
            "summary": "서버가 정상적으로 실행 중입니다. 뉴스 피드 연결을 기다리고 있습니다.",
            "url": "https://www.hankyung.com/economy",
            "pubDate": "", "time": "방금 전", "tags": [],
        },
    ]

# ────────────────────────────────────────────────────────────
#  백그라운드 자동 갱신
# ────────────────────────────────────────────────────────────
def background_fetcher():
    """5분마다 뉴스 자동 갱신"""
    while True:
        try:
            fetch_all_news(force=True)
            print(f"[{datetime.now().strftime('%H:%M:%S')}] ✅ 뉴스 갱신 완료 — {len(news_cache)}건")
        except Exception as e:
            print(f"[{datetime.now().strftime('%H:%M:%S')}] ❌ 뉴스 갱신 오류: {e}")
        time.sleep(300)

# ────────────────────────────────────────────────────────────
#  시장 지수 (샘플 — 실제는 yfinance 사용 권장)
# ────────────────────────────────────────────────────────────
MARKET_BASE = [
    {"name": "코스피",   "sub": "KOSPI",   "val": 2714.28, "fmt": ",.2f", "dir": "up",  "pct":  0.46, "spark": [2680,2692,2688,2700,2695,2710,2714]},
    {"name": "코스닥",   "sub": "KOSDAQ",  "val":  876.45, "fmt": ",.2f", "dir": "dn",  "pct": -0.48, "spark": [882,880,876,879,875,878,876]},
    {"name": "S&P 500",  "sub": "SPX",     "val": 5204.34, "fmt": ",.2f", "dir": "dn",  "pct": -0.60, "spark": [5240,5230,5220,5210,5215,5208,5204]},
    {"name": "나스닥",   "sub": "NASDAQ",  "val":16315.70, "fmt": ",.2f", "dir": "up",  "pct":  0.30, "spark": [16250,16270,16280,16295,16305,16310,16316]},
    {"name": "달러/원",  "sub": "USD/KRW", "val": 1382.50, "fmt": ",.1f", "dir": "dn",  "pct":  0.38, "spark": [1375,1378,1379,1381,1380,1382,1383]},
    {"name": "WTI 원유", "sub": "Crude",   "val":   78.23, "fmt": ".2f",  "dir": "dn",  "pct": -2.71, "spark": [81,80.5,80,79,78.8,78.5,78.2], "prefix":"$"},
    {"name": "금",       "sub": "Gold/oz", "val": 2328.40, "fmt": ",.2f", "dir": "dn",  "pct": -0.79, "spark": [2350,2345,2340,2338,2332,2330,2328], "prefix":"$"},
    {"name": "비트코인", "sub": "BTC/USD", "val":60482.00, "fmt": ",.0f", "dir": "up",  "pct":  3.14, "spark": [58500,58900,59400,59800,60100,60300,60482], "prefix":"$"},
]

import random
_market_state = {m["sub"]: m["val"] for m in MARKET_BASE}

def get_market_data() -> list[dict]:
    import random
    out = []
    for m in MARKET_BASE:
        sub = m["sub"]
        prev = _market_state.get(sub, m["val"])
        delta_pct = random.uniform(-0.15, 0.15)
        new_val = prev * (1 + delta_pct / 100)
        _market_state[sub] = new_val
        diff = new_val - prev
        prefix = m.get("prefix", "")
        out.append({
            "name":  m["name"],
            "sub":   sub,
            "val":   prefix + format(new_val, m["fmt"]),
            "chg":   ("+" if diff >= 0 else "") + format(diff, ".2f"),
            "pct":   ("+" if diff >= 0 else "") + f"{delta_pct:.2f}%",
            "dir":   "up" if diff >= 0 else "dn",
            "spark": m["spark"],
        })
    return out

# ────────────────────────────────────────────────────────────
#  Flask 라우트
# ────────────────────────────────────────────────────────────
@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/news")
def api_news():
    news = fetch_all_news()
    return jsonify({"status": "ok", "count": len(news), "news": news})

@app.route("/api/news/refresh")
def api_refresh():
    news = fetch_all_news(force=True)
    return jsonify({"status": "ok", "count": len(news), "news": news})

@app.route("/api/market")
def api_market():
    return jsonify({"status": "ok", "market": get_market_data()})

@app.route("/api/status")
def api_status():
    return jsonify({
        "status": "ok",
        "cached_count": len(news_cache),
        "last_fetch": datetime.fromtimestamp(last_fetch_time).strftime("%H:%M:%S") if last_fetch_time else "미실행",
        "sources": len(RSS_SOURCES),
        "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })

# ────────────────────────────────────────────────────────────
#  서버 실행
# ────────────────────────────────────────────────────────────
import os

# gunicorn / 직접 실행 모두 백그라운드 스레드 시작
threading.Thread(target=lambda: fetch_all_news(force=True), daemon=True).start()
threading.Thread(target=background_fetcher, daemon=True).start()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print("=" * 55)
    print("  📈 MarketPulse — 실시간 경제·증권 뉴스 대시보드")
    print("=" * 55)
    print(f"  🚀 서버 시작: http://localhost:{port}")
    print(f"  📡 뉴스 소스: {len(RSS_SOURCES)}개")
    print(f"  🔄 자동 갱신: 5분마다")
    print("  종료: Ctrl+C")
    print("=" * 55)
    app.run(host="0.0.0.0", port=port, debug=False)