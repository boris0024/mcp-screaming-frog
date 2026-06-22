from mcp.server.fastmcp import FastMCP
import subprocess
import csv
import os
import json
from datetime import datetime
from pathlib import Path
from collections import Counter

mcp = FastMCP("screaming-frog")

SF_PATH = os.environ.get(
    "SF_PATH",
    r"C:\Program Files (x86)\Screaming Frog SEO Spider\ScreamingFrogSEOSpiderCli.exe",
)
RESULTS_BASE = Path(os.environ.get("SF_RESULTS", "./results"))


def _safe_float(val, default=0.0):
    try:
        return float(val) if val else default
    except (ValueError, TypeError):
        return default


def _latest_crawl() -> Path:
    if not RESULTS_BASE.exists():
        raise FileNotFoundError("No results directory. Run sf_crawl first.")
    dirs = [d for d in RESULTS_BASE.iterdir() if d.is_dir()]
    if not dirs:
        raise FileNotFoundError("No crawl results. Run sf_crawl first.")
    return max(dirs, key=os.path.getmtime)


def _find_internal_csv(crawl_dir: Path) -> Path:
    for f in crawl_dir.glob("*.csv"):
        if "internal" in f.name.lower():
            return f
    raise FileNotFoundError(f"Internal CSV not found in {crawl_dir}")


def _read_csv(path: Path, max_rows: int = 5000) -> list[dict]:
    rows = []
    for enc in ("utf-8-sig", "utf-16", "cp1251"):
        try:
            with open(path, "r", encoding=enc) as f:
                reader = csv.DictReader(f)
                for i, row in enumerate(reader):
                    if i >= max_rows:
                        break
                    rows.append(dict(row))
            return rows
        except (UnicodeDecodeError, UnicodeError):
            continue
    raise ValueError(f"Could not read CSV: {path}")


@mcp.tool()
def sf_crawl(url: str, crawl_limit: int = 0) -> str:
    """
    Crawl a website using Screaming Frog SEO Spider CLI.
    Returns a summary: URL count, status codes, issues found.

    url: Website URL (e.g. "https://example.com")
    crawl_limit: Max URLs to crawl (0 = unlimited)
    """
    RESULTS_BASE.mkdir(parents=True, exist_ok=True)

    domain = url.replace("https://", "").replace("http://", "").rstrip("/").replace("/", "_")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = RESULTS_BASE / f"{domain}_{ts}"
    out_dir.mkdir()

    cmd = [
        SF_PATH, "--crawl", url, "--headless",
        "--output-folder", str(out_dir),
        "--export-tabs", "Internal:All",
        "--overwrite",
    ]

    if crawl_limit > 0:
        cmd += ["--crawl-limit", str(crawl_limit)]

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except FileNotFoundError:
        return json.dumps({"error": f"Screaming Frog not found at: {SF_PATH}. Set SF_PATH env variable."})
    except subprocess.TimeoutExpired:
        return json.dumps({"error": "Crawl exceeded 10 minutes. Try setting crawl_limit."})

    csv_files = list(out_dir.glob("*.csv"))
    if not csv_files:
        return json.dumps({
            "error": "No CSV created. SF may have exited with an error.",
            "stderr": (proc.stderr or "")[-500:],
            "stdout": (proc.stdout or "")[-500:],
        })

    try:
        rows = _read_csv(_find_internal_csv(out_dir))
    except FileNotFoundError as e:
        return json.dumps({"error": str(e), "files": [f.name for f in csv_files]})

    statuses = Counter(r.get("Status Code", "?") for r in rows)

    titles = [r.get("Title 1", "") for r in rows]
    h1s = [r.get("H1-1", "") for r in rows]
    descs = [r.get("Meta Description 1", "") for r in rows]

    issues = {}
    issues["missing_title"] = sum(1 for t in titles if not t.strip())
    issues["title_over_60"] = sum(1 for t in titles if len(t) > 60)
    issues["duplicate_titles"] = sum(
        c - 1 for c in Counter(t for t in titles if t.strip()).values() if c > 1
    )
    issues["missing_h1"] = sum(1 for h in h1s if not h.strip())
    issues["duplicate_h1"] = sum(
        c - 1 for c in Counter(h for h in h1s if h.strip()).values() if c > 1
    )
    issues["missing_meta_desc"] = sum(1 for d in descs if not d.strip())
    issues["non_200"] = sum(1 for r in rows if r.get("Status Code") != "200")
    issues["non_indexable"] = sum(
        1 for r in rows if r.get("Indexability", "").lower() not in ("indexable", "")
    )
    issues["slow_over_2s"] = sum(
        1 for r in rows if _safe_float(r.get("Response Time")) > 2.0
    )

    return json.dumps(
        {
            "crawl_dir": str(out_dir),
            "total_urls": len(rows),
            "status_codes": dict(statuses.most_common()),
            "issues": {k: v for k, v in issues.items() if v > 0},
            "files": [f.name for f in csv_files],
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def sf_get_issues(issue_type: str = "all", limit: int = 50) -> str:
    """
    Detailed list of SEO issues from the latest crawl.

    issue_type: type of issue -
        "all", "titles", "h1", "meta_desc", "404", "redirects",
        "canonicals", "slow", "noindex", "duplicates"
    limit: max number of results
    """
    rows = _read_csv(_find_internal_csv(_latest_crawl()))
    results = []

    def add(issue, row, **extra):
        entry = {"issue": issue, "url": row.get("Address", "")}
        entry.update(extra)
        results.append(entry)

    types = (
        [issue_type]
        if issue_type != "all"
        else [
            "titles", "h1", "meta_desc", "404", "redirects",
            "canonicals", "slow", "noindex", "duplicates",
        ]
    )

    for it in types:
        if it == "titles":
            for r in rows:
                t = r.get("Title 1", "")
                if not t.strip():
                    add("missing_title", r)
                elif len(t) > 60:
                    add("title_too_long", r, title=t, length=len(t))
                elif len(t) < 30 and t.strip():
                    add("title_too_short", r, title=t, length=len(t))

        elif it == "h1":
            for r in rows:
                h = r.get("H1-1", "")
                if not h.strip():
                    add("missing_h1", r)

        elif it == "meta_desc":
            for r in rows:
                d = r.get("Meta Description 1", "")
                if not d.strip():
                    add("missing_meta_desc", r)
                elif len(d) > 160:
                    add("meta_desc_too_long", r, length=len(d))

        elif it == "404":
            for r in rows:
                s = r.get("Status Code", "")
                if s in ("404", "410"):
                    add(f"status_{s}", r)

        elif it == "redirects":
            for r in rows:
                s = r.get("Status Code", "")
                if s.startswith("3"):
                    add("redirect", r, status=s, to=r.get("Redirect URL", ""))

        elif it == "canonicals":
            for r in rows:
                c = r.get("Canonical Link Element 1", "")
                url = r.get("Address", "")
                if not c.strip():
                    add("missing_canonical", r)
                elif c.rstrip("/") != url.rstrip("/"):
                    add("non_self_canonical", r, canonical=c)

        elif it == "slow":
            for r in rows:
                t = _safe_float(r.get("Response Time"))
                if t > 2.0:
                    add("slow", r, response_time=round(t, 2))

        elif it == "noindex":
            for r in rows:
                idx = r.get("Indexability", "")
                if idx and idx.lower() != "indexable":
                    add("non_indexable", r, reason=r.get("Indexability Status", ""))

        elif it == "duplicates":
            title_map = {}
            h1_map = {}
            for r in rows:
                t = r.get("Title 1", "").strip()
                h = r.get("H1-1", "").strip()
                if t:
                    title_map.setdefault(t, []).append(r.get("Address", ""))
                if h:
                    h1_map.setdefault(h, []).append(r.get("Address", ""))
            for title, urls in title_map.items():
                if len(urls) > 1:
                    results.append(
                        {"issue": "duplicate_title", "title": title, "urls": urls}
                    )
            for h1, urls in h1_map.items():
                if len(urls) > 1:
                    results.append({"issue": "duplicate_h1", "h1": h1, "urls": urls})

    return json.dumps(
        {
            "issue_type": issue_type,
            "total": len(results),
            "showing": min(limit, len(results)),
            "issues": results[:limit],
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def sf_get_page(url_pattern: str) -> str:
    """
    SEO data for URLs matching a pattern from the latest crawl.

    url_pattern: URL substring (e.g. "/services/" finds all service pages)
    """
    rows = _read_csv(_find_internal_csv(_latest_crawl()))

    fields = [
        "Address", "Status Code", "Title 1", "Title 1 Length",
        "Meta Description 1", "Meta Description 1 Length",
        "H1-1", "H2-1", "Word Count", "Indexability",
        "Indexability Status", "Canonical Link Element 1",
        "Response Time", "Crawl Depth", "Unique Inlinks",
        "Unique Outlinks", "Redirect URL", "Content Type", "Size (Bytes)",
    ]

    matches = []
    for r in rows:
        if url_pattern.lower() in r.get("Address", "").lower():
            matches.append({k: r.get(k, "") for k in fields if r.get(k, "")})

    return json.dumps(
        {"pattern": url_pattern, "total": len(matches), "pages": matches[:100]},
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def sf_list_crawls() -> str:
    """List all saved crawl results."""
    if not RESULTS_BASE.exists():
        return json.dumps({"crawls": []})

    crawls = []
    for d in sorted(RESULTS_BASE.iterdir(), key=os.path.getmtime, reverse=True):
        if not d.is_dir():
            continue
        csvs = list(d.glob("*.csv"))
        url_count = 0
        for f in csvs:
            if "internal" in f.name.lower():
                try:
                    with open(f, "r", encoding="utf-8-sig") as fh:
                        url_count = sum(1 for _ in fh) - 1
                except Exception:
                    pass
                break
        crawls.append(
            {
                "name": d.name,
                "date": datetime.fromtimestamp(d.stat().st_mtime).strftime(
                    "%Y-%m-%d %H:%M"
                ),
                "urls": url_count,
                "files": [f.name for f in csvs],
            }
        )

    return json.dumps({"crawls": crawls}, ensure_ascii=False, indent=2)


@mcp.tool()
def quick_seo_check(url: str) -> str:
    """
    Quick SEO check of a single page WITHOUT Screaming Frog (2-3 sec).
    Checks title, meta description, H1, canonical, Schema.org, image alts.

    url: Full page URL
    """
    import httpx
    from bs4 import BeautifulSoup
    from urllib.parse import urlparse

    try:
        resp = httpx.get(
            url,
            follow_redirects=True,
            timeout=15,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
        )
    except Exception as e:
        return json.dumps({"error": str(e)})

    soup = BeautifulSoup(resp.text, "html.parser")

    title = (soup.title.string or "").strip() if soup.title else ""

    meta_desc_tag = soup.find("meta", attrs={"name": "description"})
    meta_desc = meta_desc_tag.get("content", "") if meta_desc_tag else ""

    h1s = [h.get_text(strip=True) for h in soup.find_all("h1")]
    h2s = [h.get_text(strip=True) for h in soup.find_all("h2")]

    can_tag = soup.find("link", rel="canonical")
    canonical = can_tag.get("href", "") if can_tag else ""

    rob_tag = soup.find("meta", attrs={"name": "robots"})
    robots = rob_tag.get("content", "") if rob_tag else ""

    schemas = []
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            d = json.loads(s.string)
            if isinstance(d, dict):
                schemas.append(d.get("@type", "?"))
            elif isinstance(d, list):
                schemas.extend(
                    x.get("@type", "?") for x in d if isinstance(x, dict)
                )
        except Exception:
            pass

    imgs = soup.find_all("img")
    no_alt = [i.get("src", "")[:80] for i in imgs if not i.get("alt")]

    base = urlparse(url).netloc
    int_links = ext_links = 0
    for a in soup.find_all("a", href=True):
        p = urlparse(a["href"])
        if p.netloc and p.netloc != base:
            ext_links += 1
        elif a["href"].startswith("/") or p.netloc == base:
            int_links += 1

    issues = []
    if not title:
        issues.append("Missing title")
    elif len(title) > 60:
        issues.append(f"Title too long ({len(title)})")
    if not meta_desc:
        issues.append("Missing meta description")
    elif len(meta_desc) > 160:
        issues.append(f"Meta desc too long ({len(meta_desc)})")
    if not h1s:
        issues.append("Missing H1")
    elif len(h1s) > 1:
        issues.append(f"Multiple H1 ({len(h1s)})")
    if not canonical:
        issues.append("Missing canonical")
    if "noindex" in robots.lower():
        issues.append("Noindex")
    if no_alt:
        issues.append(f"{len(no_alt)} images without alt")

    return json.dumps(
        {
            "url": url,
            "final_url": str(resp.url),
            "status": resp.status_code,
            "response_ms": round(resp.elapsed.total_seconds() * 1000),
            "title": title,
            "title_len": len(title),
            "meta_desc": meta_desc,
            "meta_desc_len": len(meta_desc),
            "h1": h1s,
            "h2": h2s[:10],
            "canonical": canonical,
            "robots": robots,
            "schema_types": schemas,
            "word_count": len(soup.get_text().split()),
            "images": len(imgs),
            "images_no_alt": len(no_alt),
            "internal_links": int_links,
            "external_links": ext_links,
            "issues": issues,
        },
        ensure_ascii=False,
        indent=2,
    )


if __name__ == "__main__":
    mcp.run()
