#!/usr/bin/env python3
"""
Hantavirus / MV Hondius news + science monitoring agent.

Runs one monitoring pass, writes a Markdown update, and optionally sends the update
through SMTP email or a webhook. Schedule it with cron, systemd timer, or GitHub
Actions.
"""
from __future__ import annotations

import argparse
import asyncio
import email.utils
import hashlib
import html
import json
import os
import re
import smtplib
import ssl
import sys
import textwrap
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse, quote_plus

import aiohttp
import feedparser
import yaml
from bs4 import BeautifulSoup
from dotenv import load_dotenv

try:
    import trafilatura
except Exception:  # pragma: no cover - trafilatura is optional but recommended
    trafilatura = None

USER_AGENT = (
    "HantavirusNewsAgent/1.0 (+local monitoring script; contact configured owner) "
    "Python aiohttp"
)


@dataclass(slots=True)
class Item:
    title: str
    url: str
    source: str
    source_type: str
    published: str | None = None
    summary: str = ""
    text: str = ""
    credibility: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def domain(self) -> str:
        return domain_of(self.url)

    @property
    def stable_text(self) -> str:
        bits = [self.title, self.url, self.source, self.published or "", self.summary, self.text[:4000]]
        return "\n".join(bit for bit in bits if bit)


# ----------------------------- config + state -----------------------------

def load_config(path: str | Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_state(path: Path) -> dict[str, Any]:
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"items": {}, "runs": []}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False, sort_keys=True)
    tmp.replace(path)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()


def canonical_url(url: str) -> str:
    """Remove common tracking parameters and normalize the netloc/path."""
    try:
        parsed = urlparse(url)
        query = []
        for key, value in parse_qsl(parsed.query, keep_blank_values=True):
            key_l = key.lower()
            if key_l.startswith("utm_") or key_l in {"fbclid", "gclid", "mc_cid", "mc_eid"}:
                continue
            query.append((key, value))
        netloc = parsed.netloc.lower().removeprefix("www.")
        return urlunparse((parsed.scheme or "https", netloc, parsed.path.rstrip("/"), "", urlencode(query), ""))
    except Exception:
        return url.strip()


def domain_of(url: str) -> str:
    try:
        return urlparse(url).netloc.lower().removeprefix("www.")
    except Exception:
        return ""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ----------------------------- fetching -----------------------------

async def fetch_text(session: aiohttp.ClientSession, url: str, timeout_s: int = 20) -> str | None:
    try:
        async with session.get(url, timeout=timeout_s, allow_redirects=True) as resp:
            if resp.status >= 400:
                return None
            content_type = resp.headers.get("content-type", "")
            if "json" in content_type:
                return await resp.text()
            # This agent focuses on HTML/RSS/XML/JSON. PDFs can be added later.
            return await resp.text(errors="ignore")
    except Exception:
        return None


async def fetch_json(session: aiohttp.ClientSession, url: str, timeout_s: int = 25) -> dict[str, Any] | None:
    try:
        async with session.get(url, timeout=timeout_s, allow_redirects=True) as resp:
            if resp.status >= 400:
                return None
            return await resp.json(content_type=None)
    except Exception:
        return None


def extract_page(html_text: str, url: str) -> tuple[str, str, str]:
    """Return title, summary, main text from an HTML document."""
    text = ""
    if trafilatura is not None:
        try:
            extracted = trafilatura.extract(html_text, url=url, include_comments=False, include_tables=False)
            if extracted:
                text = extracted.strip()
        except Exception:
            text = ""

    soup = BeautifulSoup(html_text, "html.parser")
    title = ""
    if soup.title and soup.title.string:
        title = soup.title.string.strip()
    if not title:
        meta_title = soup.find("meta", attrs={"property": "og:title"}) or soup.find("meta", attrs={"name": "title"})
        if meta_title and meta_title.get("content"):
            title = meta_title["content"].strip()

    summary = ""
    for attrs in ({"name": "description"}, {"property": "og:description"}, {"name": "twitter:description"}):
        meta = soup.find("meta", attrs=attrs)
        if meta and meta.get("content"):
            summary = meta["content"].strip()
            break

    if not text:
        for tag in soup(["script", "style", "nav", "footer", "aside"]):
            tag.decompose()
        text = " ".join(soup.get_text(" ").split())[:8000]

    return html.unescape(title), html.unescape(summary), html.unescape(text)


async def fetch_page_item(session: aiohttp.ClientSession, url: str, source_type: str, source: str) -> Item | None:
    raw = await fetch_text(session, url)
    if not raw:
        return None
    title, summary, text = extract_page(raw, url)
    if not title and not summary and not text:
        return None
    return Item(
        title=title or url,
        url=canonical_url(url),
        source=source or domain_of(url),
        source_type=source_type,
        summary=summary,
        text=text,
    )


async def fetch_rss_feed(session: aiohttp.ClientSession, url: str, source_type: str = "rss") -> list[Item]:
    raw = await fetch_text(session, url)
    if not raw:
        return []
    feed = feedparser.parse(raw)
    items: list[Item] = []
    source_title = (feed.feed.get("title") or domain_of(url) or "RSS").strip()
    for entry in feed.entries[:50]:
        link = entry.get("link") or url
        title = html.unescape((entry.get("title") or link).strip())
        summary = BeautifulSoup(entry.get("summary", ""), "html.parser").get_text(" ").strip()
        published = entry.get("published") or entry.get("updated")
        source = source_title
        if entry.get("source") and entry.source.get("title"):
            source = entry.source.title
        items.append(
            Item(
                title=title,
                url=canonical_url(link),
                source=source,
                source_type=source_type,
                published=published,
                summary=html.unescape(summary),
                raw={"feed": url},
            )
        )
    return items


def google_news_rss_url(query: str, lang: str = "en-GB", region: str = "GB") -> str:
    return (
        "https://news.google.com/rss/search?q="
        + quote_plus(query)
        + f"&hl={lang}&gl={region}&ceid={region}:en"
    )


async def fetch_google_news(session: aiohttp.ClientSession, query: str, lang: str, region: str) -> list[Item]:
    url = google_news_rss_url(query, lang=lang, region=region)
    items = await fetch_rss_feed(session, url, source_type="news")
    for item in items:
        item.raw["query"] = query
    return items


async def fetch_gdelt(session: aiohttp.ClientSession, query: str, max_records: int = 25, timespan: str = "7d") -> list[Item]:
    url = (
        "https://api.gdeltproject.org/api/v2/doc/doc?"
        + urlencode(
            {
                "query": query,
                "mode": "artlist",
                "format": "json",
                "maxrecords": str(max_records),
                "sort": "hybridrel",
                "timespan": timespan,
            }
        )
    )
    data = await fetch_json(session, url)
    if not data:
        return []
    out: list[Item] = []
    for art in data.get("articles", [])[:max_records]:
        out.append(
            Item(
                title=html.unescape(art.get("title") or art.get("url") or "Untitled"),
                url=canonical_url(art.get("url") or ""),
                source=art.get("sourceCommonName") or domain_of(art.get("url") or ""),
                source_type="news",
                published=art.get("seendate"),
                summary=html.unescape(art.get("socialimage", "")),
                raw={"query": query, "gdelt": True},
            )
        )
    return [i for i in out if i.url]


async def fetch_europe_pmc(session: aiohttp.ClientSession, query: str, page_size: int = 20) -> list[Item]:
    url = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + urlencode(
        {
            "query": query,
            "format": "json",
            "pageSize": str(page_size),
            "sort": "P_PDATE_D",
        }
    )
    data = await fetch_json(session, url)
    if not data:
        return []
    out: list[Item] = []
    for result in data.get("resultList", {}).get("result", [])[:page_size]:
        title = result.get("title") or "Untitled paper"
        abstract = result.get("abstractText") or ""
        journal = result.get("journalTitle") or "Europe PMC"
        pmid = result.get("pmid")
        doi = result.get("doi")
        if pmid:
            link = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        elif doi:
            link = f"https://doi.org/{doi}"
        else:
            link = result.get("fullTextUrlList", {}).get("fullTextUrl", [{}])[0].get("url", "https://europepmc.org")
        out.append(
            Item(
                title=html.unescape(title),
                url=canonical_url(link),
                source=journal,
                source_type="scientific",
                published=result.get("firstPublicationDate") or result.get("pubYear"),
                summary=html.unescape(BeautifulSoup(abstract, "html.parser").get_text(" ")),
                raw={"query": query, "pmid": pmid, "doi": doi, "source": "EuropePMC"},
            )
        )
    return out


async def fetch_pubmed(session: aiohttp.ClientSession, query: str, retmax: int = 20) -> list[Item]:
    esearch = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?" + urlencode(
        {"db": "pubmed", "term": query, "retmode": "json", "retmax": str(retmax), "sort": "date"}
    )
    data = await fetch_json(session, esearch)
    ids = []
    if data:
        ids = data.get("esearchresult", {}).get("idlist", [])[:retmax]
    if not ids:
        return []
    efetch = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?" + urlencode(
        {"db": "pubmed", "id": ",".join(ids), "retmode": "xml"}
    )
    raw = await fetch_text(session, efetch)
    if not raw:
        return []
    out: list[Item] = []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []

    for article in root.findall(".//PubmedArticle"):
        pmid = (article.findtext(".//PMID") or "").strip()
        title = " ".join("".join(article.find(".//ArticleTitle").itertext()).split()) if article.find(".//ArticleTitle") is not None else f"PubMed {pmid}"
        abstract_parts = []
        for node in article.findall(".//AbstractText"):
            label = node.attrib.get("Label")
            node_text = " ".join("".join(node.itertext()).split())
            if node_text:
                abstract_parts.append(f"{label}: {node_text}" if label else node_text)
        journal = article.findtext(".//Journal/Title") or "PubMed"
        year = article.findtext(".//ArticleDate/Year") or article.findtext(".//PubDate/Year")
        out.append(
            Item(
                title=html.unescape(title),
                url=canonical_url(f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"),
                source=journal,
                source_type="scientific",
                published=year,
                summary=html.unescape(" ".join(abstract_parts)),
                raw={"query": query, "pmid": pmid, "source": "PubMed"},
            )
        )
    return out


# ----------------------------- filtering + scoring -----------------------------

def flatten_domains(config: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for group, domains in config.get("trusted_domains", {}).items():
        for d in domains or []:
            out[d.lower().removeprefix("www.")] = group
    return out


def score_item(item: Item, config: dict[str, Any]) -> float:
    domain = item.domain
    trusted = flatten_domains(config)
    if domain in trusted or any(domain.endswith("." + d) for d in trusted):
        group = trusted.get(domain) or next((g for d, g in trusted.items() if domain.endswith("." + d)), "")
        if group == "health_agencies":
            return 5.0
        if group == "scientific":
            return 4.7
        if group == "wire_news":
            return 4.6
        if group == "news":
            return 4.0
        return 3.8
    if item.source_type == "scientific":
        return 4.4
    if item.source_type in {"official", "primary"}:
        return 4.8
    if item.source_type == "news":
        return 2.8
    return 2.0


def has_relevance_signal(item: Item, config: dict[str, Any]) -> bool:
    text = " ".join([item.title, item.summary, item.text[:1000], item.url]).lower()
    signals = [s.lower() for s in config.get("relevance_signals", [])]
    return any(sig in text for sig in signals)


def dedupe_items(items: Iterable[Item]) -> list[Item]:
    by_url: dict[str, Item] = {}
    for item in items:
        key = canonical_url(item.url)
        if not key:
            continue
        existing = by_url.get(key)
        if not existing or len(item.summary) + len(item.text) > len(existing.summary) + len(existing.text):
            by_url[key] = item
    # Light title dedupe where feeds point to duplicate syndicated copies.
    seen_titles: set[str] = set()
    out: list[Item] = []
    for item in by_url.values():
        title_key = re.sub(r"[^a-z0-9]+", " ", item.title.lower()).strip()[:120]
        if title_key and title_key in seen_titles and item.credibility < 4.5:
            continue
        seen_titles.add(title_key)
        out.append(item)
    return out


def detect_new_or_changed(items: Iterable[Item], state: dict[str, Any]) -> list[Item]:
    changed: list[Item] = []
    for item in items:
        key = canonical_url(item.url)
        digest = sha256_text(item.stable_text)
        prior = state.get("items", {}).get(key)
        if not prior or prior.get("hash") != digest:
            changed.append(item)
        state.setdefault("items", {})[key] = {
            "hash": digest,
            "title": item.title,
            "source": item.source,
            "source_type": item.source_type,
            "credibility": item.credibility,
            "last_seen_utc": now_iso(),
        }
    return changed


# ----------------------------- synthesis -----------------------------

NUMBER_PATTERNS = [
    ("fatalities", re.compile(r"\b(\d+)\s+(?:people|passengers|individuals|patients)?\s*(?:have\s+)?(?:died|dead|deaths?)\b", re.I)),
    ("confirmed cases", re.compile(r"\b(\d+)\s+(?:case|cases)\s+(?:of\s+)?(?:hantavirus\s+)?(?:has\s+been\s+|have\s+been\s+)?confirmed\b", re.I)),
    ("suspected cases", re.compile(r"\b(\d+)\s+(?:suspected|additional suspected)\s+(?:case|cases)\b", re.I)),
    ("affected people", re.compile(r"\b(\d+)\s+(?:individuals|people|passengers)\s+(?:were\s+)?affected\b", re.I)),
    ("ICU patients", re.compile(r"\b(\d+)\s+(?:person|patient|individual)?\s*(?:is|are|was|were)?\s*(?:in\s+)?intensive care\b", re.I)),
]


def collect_numeric_claims(items: Iterable[Item]) -> dict[str, list[tuple[str, str, str]]]:
    claims: dict[str, list[tuple[str, str, str]]] = {}
    for item in items:
        blob = " ".join([item.title, item.summary, item.text[:2000]])
        for label, pattern in NUMBER_PATTERNS:
            for match in pattern.finditer(blob):
                claims.setdefault(label, []).append((match.group(1), item.source, item.url))
    return claims


def consensus_claims(items: list[Item]) -> list[str]:
    claims = collect_numeric_claims(items)
    lines: list[str] = []
    for label, hits in claims.items():
        counts: dict[str, set[str]] = {}
        for value, source, _url in hits:
            counts.setdefault(value, set()).add(source)
        if not counts:
            continue
        value, sources = sorted(counts.items(), key=lambda kv: (len(kv[1]), kv[0]), reverse=True)[0]
        lines.append(f"- {label.title()}: **{value}** reported by {len(sources)} source(s): {', '.join(sorted(list(sources))[:4])}.")
    return lines


def one_line(item: Item) -> str:
    pub = f" · {item.published}" if item.published else ""
    source = item.source or item.domain
    return f"- **{source}**{pub}: {item.title} — {item.url}"


def build_synthesis(items: list[Item], config: dict[str, Any], changed_only: bool) -> str:
    generated = now_iso()
    topic = config.get("topic", {}).get("name", "Monitored topic")
    by_type: dict[str, list[Item]] = {"official": [], "scientific": [], "news": [], "primary": [], "rss": [], "other": []}
    for item in sorted(items, key=lambda x: (x.credibility, x.published or ""), reverse=True):
        by_type.setdefault(item.source_type, []).append(item)

    high_cred = [i for i in items if i.credibility >= 4.0]
    changed_word = "new or changed" if changed_only else "current"
    lines = [
        f"# {topic} — monitoring update",
        "",
        f"Generated: **{generated}**",
        f"Scope: **{changed_word} items** from monitored news, official public-health, and scientific sources.",
        "",
        "## Current evidence snapshot",
    ]

    consensus = consensus_claims(high_cred or items)
    if consensus:
        lines.extend(consensus)
    else:
        lines.append("- No stable numeric consensus was detected in this run. Review source list below.")

    lines.extend([
        "",
        "## Scientific/public-health context to keep anchored",
        "- Hantaviruses are rodent-borne viruses; exposure usually involves infected rodent urine, droppings, saliva, or contaminated dust.",
        "- Most hantaviruses are not considered person-to-person infections. Andes virus is the important exception reported in Argentina/Chile, so sequencing and exposure history matter.",
        "- Signals that would materially change the risk assessment: confirmed virus species/lineage, evidence of onboard rodent contamination, evidence of human-to-human spread, confirmed case counts, exposure locations, and official quarantine/contact-tracing decisions.",
        "",
        "## Highest-priority items",
    ])

    priority = sorted(high_cred or items, key=lambda x: (x.credibility, x.published or ""), reverse=True)[:10]
    lines.extend(one_line(i) for i in priority)

    if by_type.get("scientific"):
        lines.extend(["", "## Scientific literature signals"])
        lines.extend(one_line(i) for i in by_type["scientific"][:10])

    if by_type.get("official") or by_type.get("primary"):
        lines.extend(["", "## Official / primary-source signals"])
        official_items = by_type.get("official", []) + by_type.get("primary", [])
        lines.extend(one_line(i) for i in official_items[:10])

    lines.extend(["", "## All retained sources", ""])
    for idx, item in enumerate(sorted(items, key=lambda x: (x.credibility, x.source_type), reverse=True), start=1):
        lines.append(
            f"{idx}. [{item.source_type}; credibility {item.credibility:.1f}] "
            f"{item.source or item.domain}: {item.title} — {item.url}"
        )
    lines.append("")
    lines.append("---")
    lines.append("This agent is a triage/synthesis tool, not medical advice. It should prioritize official health-agency updates and laboratory/epidemiological evidence over social media or unsourced reports.")
    return "\n".join(lines)


# ----------------------------- notifications -----------------------------

async def send_webhook(markdown: str) -> bool:
    webhook = os.getenv("WEBHOOK_URL")
    if not webhook:
        return False
    kind = os.getenv("WEBHOOK_KIND", "generic").lower()
    # Discord has a ~2000 char content limit; Slack handles text better but shorter is still safer.
    content = markdown if len(markdown) < 1800 else markdown[:1750] + "\n\n[truncated — see generated Markdown file]"
    if kind == "discord":
        payload = {"content": content}
    else:
        payload = {"text": content}
    try:
        async with aiohttp.ClientSession(headers={"User-Agent": USER_AGENT}) as session:
            async with session.post(webhook, json=payload, timeout=15) as resp:
                return resp.status < 400
    except Exception:
        return False


def send_email(markdown: str, subject: str) -> bool:
    host = os.getenv("SMTP_HOST")
    to_addr = os.getenv("EMAIL_TO")
    from_addr = os.getenv("EMAIL_FROM") or os.getenv("SMTP_USER")
    if not (host and to_addr and from_addr):
        return False

    port = int(os.getenv("SMTP_PORT", "587"))
    user = os.getenv("SMTP_USER")
    password = os.getenv("SMTP_PASSWORD")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["Date"] = email.utils.format_datetime(datetime.now(timezone.utc))
    msg.set_content(markdown)
    try:
        context = ssl.create_default_context()
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.starttls(context=context)
            if user and password:
                smtp.login(user, password)
            smtp.send_message(msg)
        return True
    except Exception:
        return False


# ----------------------------- main agent run -----------------------------

async def collect_items(config: dict[str, Any]) -> list[Item]:
    timeout = aiohttp.ClientTimeout(total=int(config.get("network", {}).get("total_timeout_seconds", 90)))
    headers = {"User-Agent": config.get("network", {}).get("user_agent", USER_AGENT)}
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        tasks: list[asyncio.Task[Any]] = []

        # Direct monitored pages: BBC article, WHO/CDC/ECDC guidance, operator statements, etc.
        for page in config.get("monitored_pages", []):
            tasks.append(
                asyncio.create_task(
                    fetch_page_item(
                        session,
                        page["url"] if isinstance(page, dict) else str(page),
                        page.get("type", "official") if isinstance(page, dict) else "official",
                        page.get("source", "") if isinstance(page, dict) else "",
                    )
                )
            )

        # RSS feeds.
        for feed in config.get("rss_feeds", []):
            url = feed["url"] if isinstance(feed, dict) else str(feed)
            source_type = feed.get("type", "rss") if isinstance(feed, dict) else "rss"
            tasks.append(asyncio.create_task(fetch_rss_feed(session, url, source_type=source_type)))

        # News search queries.
        news_cfg = config.get("news_search", {})
        lang = news_cfg.get("language", "en-GB")
        region = news_cfg.get("region", "GB")
        timespan = news_cfg.get("timespan", "7d")
        max_records = int(news_cfg.get("max_records_per_query", 25))
        for query in config.get("queries", []):
            if news_cfg.get("use_google_news_rss", True):
                tasks.append(asyncio.create_task(fetch_google_news(session, query, lang, region)))
            if news_cfg.get("use_gdelt", True):
                tasks.append(asyncio.create_task(fetch_gdelt(session, query, max_records=max_records, timespan=timespan)))

        # Scientific sources.
        sci_cfg = config.get("scientific_search", {})
        page_size = int(sci_cfg.get("page_size", 20))
        for query in config.get("scientific_queries", []):
            if sci_cfg.get("use_europe_pmc", True):
                tasks.append(asyncio.create_task(fetch_europe_pmc(session, query, page_size=page_size)))
            if sci_cfg.get("use_pubmed", True):
                tasks.append(asyncio.create_task(fetch_pubmed(session, query, retmax=page_size)))

        results = await asyncio.gather(*tasks, return_exceptions=True)

    items: list[Item] = []
    for result in results:
        if isinstance(result, Exception) or result is None:
            continue
        if isinstance(result, Item):
            items.append(result)
        elif isinstance(result, list):
            items.extend([x for x in result if isinstance(x, Item)])

    for item in items:
        item.credibility = score_item(item, config)

    min_score = float(config.get("filters", {}).get("minimum_credibility", 2.8))
    items = [i for i in items if i.credibility >= min_score and has_relevance_signal(i, config)]
    return dedupe_items(items)


async def run_once(config_path: Path, output_dir: Path, dry_run: bool = False, notify: bool = True, include_all: bool = False) -> Path | None:
    load_dotenv()
    config = load_config(config_path)
    output_dir.mkdir(parents=True, exist_ok=True)
    state_path = output_dir / "state.json"
    state = load_state(state_path)

    items = await collect_items(config)
    changed = detect_new_or_changed(items, state)
    retained = items if include_all else changed

    state.setdefault("runs", []).append(
        {"run_utc": now_iso(), "items_seen": len(items), "items_new_or_changed": len(changed)}
    )
    state["runs"] = state["runs"][-100:]

    if not retained:
        if not dry_run:
            save_state(state_path, state)
        print("No new or changed relevant items detected.")
        return None

    synthesis = build_synthesis(retained, config, changed_only=not include_all)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out_file = output_dir / f"update-{stamp}.md"
    out_file.write_text(synthesis, encoding="utf-8")

    if not dry_run:
        save_state(state_path, state)

    if notify and not dry_run:
        subject = config.get("notifications", {}).get("subject", "Hantavirus monitoring update")
        email_ok = send_email(synthesis, subject=subject)
        webhook_ok = await send_webhook(synthesis)
        print(f"Notification status: email={email_ok}, webhook={webhook_ok}")

    print(f"Wrote {out_file}")
    return out_file


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Monitor MV Hondius/hantavirus news, official updates, and scientific sources.")
    p.add_argument("--config", default="config.yaml", help="Path to YAML config")
    p.add_argument("--output", default="updates", help="Directory for updates and state")
    p.add_argument("--dry-run", action="store_true", help="Do not update state or send notifications")
    p.add_argument("--no-notify", action="store_true", help="Write Markdown only")
    p.add_argument("--include-all", action="store_true", help="Synthesize all retained items, not just new/changed ones")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    try:
        asyncio.run(
            run_once(
                config_path=Path(args.config),
                output_dir=Path(args.output),
                dry_run=args.dry_run,
                notify=not args.no_notify,
                include_all=args.include_all,
            )
        )
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
