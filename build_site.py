#!/usr/bin/env python3
"""Build a simple static website and RSS feed from agent-generated Markdown updates.

This script intentionally uses only the Python standard library. It reads files like
updates/update-YYYYMMDD-HHMMSS.md and writes a static site into public/ by default.
"""
from __future__ import annotations

import argparse
import email.utils
import html
import os
import re
import shutil
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"


def read_config_summary(path: Path) -> dict[str, str]:
    """Read only the few fields we need without requiring PyYAML."""
    data = {"name": "Hantavirus monitoring updates", "primary_url": ""}
    if not path.exists():
        return data
    text = path.read_text(encoding="utf-8", errors="ignore")
    in_topic = False
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if re.match(r"^topic:\s*$", line):
            in_topic = True
            continue
        if in_topic and re.match(r"^[A-Za-z0-9_]+:\s*", line) and not line.startswith(" "):
            in_topic = False
        if in_topic:
            m = re.match(r"^\s+([A-Za-z0-9_]+):\s*(.*)$", line)
            if not m:
                continue
            key, value = m.group(1), m.group(2).strip()
            value = value.strip('"\'')
            if key in {"name", "primary_url"}:
                data[key] = value
    return data


def normalize_base_url(url: str | None) -> str:
    if not url:
        return ""
    url = url.strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url):
        url = "https://" + url
    return url.rstrip("/") + "/"


def infer_site_url(explicit: str | None = None) -> str:
    configured = explicit or os.getenv("SITE_URL")
    if configured:
        return normalize_base_url(configured)
    repo = os.getenv("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, repo_name = repo.split("/", 1)
        if repo_name.lower() == f"{owner.lower()}.github.io":
            return f"https://{owner}.github.io/"
        return f"https://{owner}.github.io/{repo_name}/"
    return ""


def absolute_link(base_url: str, relative_path: str) -> str:
    return urljoin(base_url, relative_path.lstrip("/")) if base_url else relative_path


def parse_update_datetime(path: Path, text: str) -> datetime:
    m = re.search(r"Generated:\s*\*\*([^*]+)\*\*", text)
    if m:
        raw = m.group(1).strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(raw)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    m = re.search(r"update-(\d{8})-(\d{6})", path.name)
    if m:
        try:
            return datetime.strptime("".join(m.groups()), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


def title_from_markdown(path: Path, text: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return path.stem.replace("-", " ").title()


def summarize_markdown(text: str, limit: int = 900) -> str:
    clean = re.sub(r"[#*_`>\[\]]", "", text)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean[:limit] + ("…" if len(clean) > limit else "")


def linkify_escaped(escaped: str) -> str:
    def repl(match: re.Match[str]) -> str:
        url = match.group(0)
        trailing = ""
        while url and url[-1] in ".,)];":
            trailing = url[-1] + trailing
            url = url[:-1]
        return f'<a href="{url}">{url}</a>{trailing}'
    return re.sub(r"https?://[^\s<]+", repl, escaped)


def inline_md(text: str) -> str:
    escaped = html.escape(text)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    return linkify_escaped(escaped)


def markdown_to_html(markdown_text: str) -> str:
    out: list[str] = []
    open_list: str | None = None

    def close_list() -> None:
        nonlocal open_list
        if open_list:
            out.append(f"</{open_list}>")
            open_list = None

    for line in markdown_text.splitlines():
        stripped = line.strip()
        if not stripped:
            close_list()
            continue
        if stripped == "---":
            close_list()
            out.append("<hr>")
            continue
        if stripped.startswith("## "):
            close_list()
            out.append(f"<h2>{inline_md(stripped[3:])}</h2>")
            continue
        if stripped.startswith("# "):
            close_list()
            out.append(f"<h1>{inline_md(stripped[2:])}</h1>")
            continue
        if stripped.startswith("- "):
            if open_list != "ul":
                close_list()
                open_list = "ul"
                out.append("<ul>")
            out.append(f"<li>{inline_md(stripped[2:])}</li>")
            continue
        numbered = re.match(r"^(\d+)\.\s+(.*)$", stripped)
        if numbered:
            if open_list != "ol":
                close_list()
                open_list = "ol"
                out.append("<ol>")
            out.append(f"<li>{inline_md(numbered.group(2))}</li>")
            continue
        close_list()
        out.append(f"<p>{inline_md(stripped)}</p>")
    close_list()
    return "\n".join(out)


def site_css() -> str:
    return """
:root { color-scheme: light dark; }
body { font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 0; line-height: 1.55; }
main { max-width: 960px; margin: 0 auto; padding: 2rem 1rem 4rem; }
header { border-bottom: 1px solid currentColor; margin-bottom: 1.5rem; padding-bottom: 1rem; }
a { color: LinkText; }
.card { border: 1px solid currentColor; border-radius: 14px; padding: 1rem 1.25rem; margin: 1rem 0; }
.meta { opacity: 0.75; font-size: 0.95rem; }
.rss { display: inline-block; padding: 0.5rem 0.75rem; border: 1px solid currentColor; border-radius: 999px; text-decoration: none; font-weight: 650; }
ul, ol { padding-left: 1.35rem; }
li { margin: 0.35rem 0; }
code { white-space: pre-wrap; }
footer { margin-top: 3rem; opacity: 0.75; font-size: 0.9rem; }
""".strip()


def html_doc(title: str, body: str, feed_href: str = "feed.xml") -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <link rel="alternate" type="application/rss+xml" title="RSS" href="{html.escape(feed_href)}">
  <style>{site_css()}</style>
</head>
<body><main>
{body}
</main></body>
</html>
"""


def collect_updates(updates_dir: Path, site_dir: Path) -> list[dict[str, Any]]:
    rendered_updates = site_dir / "updates"
    rendered_updates.mkdir(parents=True, exist_ok=True)
    updates: list[dict[str, Any]] = []
    for md_path in sorted(updates_dir.glob("update-*.md"), reverse=True):
        text = md_path.read_text(encoding="utf-8", errors="ignore")
        dt = parse_update_datetime(md_path, text)
        title = title_from_markdown(md_path, text)
        html_name = md_path.with_suffix(".html").name
        md_name = md_path.name
        body = "\n".join([
            '<header><p><a href="../index.html">← All updates</a> · <a href="../feed.xml">RSS feed</a></p></header>',
            f'<article class="card">{markdown_to_html(text)}</article>',
            f'<footer><a href="{html.escape(md_name)}">Raw Markdown</a></footer>',
        ])
        (rendered_updates / html_name).write_text(html_doc(title, body, feed_href="../feed.xml"), encoding="utf-8")
        shutil.copyfile(md_path, rendered_updates / md_name)
        updates.append({
            "title": title,
            "text": text,
            "dt": dt,
            "html_path": f"updates/{html_name}",
            "md_path": f"updates/{md_name}",
        })
    updates.sort(key=lambda x: x["dt"], reverse=True)
    return updates


def write_index(site_dir: Path, updates: list[dict[str, Any]], config: dict[str, str], base_url: str, max_items: int) -> None:
    topic = config.get("name") or "Monitoring updates"
    primary_url = config.get("primary_url") or ""
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if updates:
        latest_html = markdown_to_html(updates[0]["text"])
        archive = "\n".join(
            f'<li><a href="{html.escape(u["html_path"])}">{html.escape(u["title"])}</a> '
            f'<span class="meta">{html.escape(u["dt"].strftime("%Y-%m-%d %H:%M UTC"))}</span></li>'
            for u in updates[:max_items]
        )
        archive_html = f"<ol>{archive}</ol>"
    else:
        latest_html = "<p>No updates yet. Run the GitHub Actions workflow once to create the first update.</p>"
        archive_html = "<p>No archived updates yet.</p>"
    primary_html = f'<p>Primary story: <a href="{html.escape(primary_url)}">{html.escape(primary_url)}</a></p>' if primary_url else ""
    body = "\n".join([
        "<header>",
        f"<h1>{html.escape(topic)}</h1>",
        '<p class="meta">Automated monitoring of credible news, official public-health sources, and scientific literature.</p>',
        '<p><a class="rss" href="feed.xml">Subscribe via RSS</a></p>',
        "</header>",
        '<section class="card"><h2>About this monitor</h2>',
        primary_html,
        '<p>This is a triage/synthesis tool, not medical advice. Prioritize official health-agency updates and laboratory or epidemiological evidence over unsourced reports.</p></section>',
        '<section><h2>Latest update</h2>',
        f'<div class="card">{latest_html}</div></section>',
        '<section><h2>Update archive</h2>',
        archive_html,
        '</section>',
        f'<footer>Last site build: {html.escape(generated)}. Feed URL: <code>{html.escape(absolute_link(base_url, "feed.xml"))}</code></footer>',
    ])
    (site_dir / "index.html").write_text(html_doc(topic, body), encoding="utf-8")


def write_feed(site_dir: Path, updates: list[dict[str, Any]], config: dict[str, str], base_url: str, max_items: int) -> None:
    ET.register_namespace("content", CONTENT_NS)
    topic = config.get("name") or "Monitoring updates"
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = f"{topic} — RSS updates"
    ET.SubElement(channel, "link").text = absolute_link(base_url, "index.html")
    ET.SubElement(channel, "description").text = "Generated news, public-health, and scientific monitoring updates."
    ET.SubElement(channel, "language").text = "en-gb"
    ET.SubElement(channel, "lastBuildDate").text = email.utils.format_datetime(datetime.now(timezone.utc))
    ET.SubElement(channel, "generator").text = "Hantavirus monitoring RSS publisher"
    for u in updates[:max_items]:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = u["title"]
        link = absolute_link(base_url, u["html_path"])
        ET.SubElement(item, "link").text = link
        guid = ET.SubElement(item, "guid", {"isPermaLink": "true"})
        guid.text = link
        ET.SubElement(item, "pubDate").text = email.utils.format_datetime(u["dt"])
        ET.SubElement(item, "description").text = summarize_markdown(u["text"], limit=900)
        ET.SubElement(item, f"{{{CONTENT_NS}}}encoded").text = markdown_to_html(u["text"])
    ET.ElementTree(rss).write(site_dir / "feed.xml", encoding="utf-8", xml_declaration=True)
    # Common alternate name some readers try.
    shutil.copyfile(site_dir / "feed.xml", site_dir / "rss.xml")


def build(updates_dir: Path, site_dir: Path, config_path: Path, site_url: str | None, max_items: int) -> None:
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / ".nojekyll").write_text("", encoding="utf-8")
    (site_dir / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")
    config = read_config_summary(config_path)
    base_url = infer_site_url(site_url)
    updates = collect_updates(updates_dir, site_dir)
    write_index(site_dir, updates, config, base_url, max_items)
    write_feed(site_dir, updates, config, base_url, max_items)
    print(f"Built {site_dir} with {len(updates)} update(s). RSS: {absolute_link(base_url, 'feed.xml')}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build static website and RSS from monitoring update Markdown files.")
    parser.add_argument("--updates", default="updates", help="Directory containing update-*.md files")
    parser.add_argument("--site", default="public", help="Directory to write the website/feed into")
    parser.add_argument("--config", default="config.yaml", help="Config file used for title/primary URL")
    parser.add_argument("--site-url", default=None, help="Public site URL; otherwise inferred from GITHUB_REPOSITORY")
    parser.add_argument("--max-items", type=int, default=30, help="Maximum archive/feed items to show")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    build(Path(args.updates), Path(args.site), Path(args.config), args.site_url, args.max_items)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
