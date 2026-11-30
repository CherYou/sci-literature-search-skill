"""Lightweight DeepXiv, Baidu Scholar, and optional evidence trace utilities (stdlib only)."""

from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from http.client import HTTPException
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


DEEPXIV = "https://data.rag.ac.cn/arxiv/"
BAIDU = "https://qianfan.baidubce.com/v2/ai_search/web_search"
MAX_BYTES = 12 * 1024 * 1024
PAGE_CHARS = 4600
ARXIV_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z][a-z.\-]+/\d{7})(?:v[1-9]\d*)?", re.I)
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
HEADING_RE = re.compile(r"^(#{1,4})[ \t]+([^\n]{1,120})$", re.M)
OBJECT_RE = re.compile(
    r"^[ \t#*>|]*(?:\*\*)?(table|figure|theorem|lemma|proposition|algorithm)[ \t]*\[?(\d+(?:\.\d+)*)\]?(?=[.:\s*|\]]|$)([^\n]{0,100})",
    re.I | re.M,
)


class ProviderError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _trace_db_path():
    raw = os.getenv("SCI_LIT_TRACE_DB", "").strip()
    return Path(raw) if raw else None


def _init_trace_db(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS tool_events ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, utc TEXT, agent_role TEXT, tool_name TEXT, "
        "purpose TEXT, summary TEXT)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS agent_drafts ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, utc TEXT, agent_role TEXT, stage TEXT, "
        "title TEXT, draft_markdown TEXT, evidence_status TEXT)"
    )


def _log_tool_event(agent_role, tool_name, purpose, summary):
    path = _trace_db_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc).strftime("%H:%M:%S")
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            _init_trace_db(db)
            db.execute(
                "INSERT INTO tool_events(utc, agent_role, tool_name, purpose, summary) VALUES (?, ?, ?, ?, ?)",
                (now, (agent_role or "main_agent").strip(), tool_name, (purpose or "").strip(), summary[:400]),
            )
    except OSError:
        pass


def record_agent_draft(agent_role, stage, title, draft_markdown, evidence_status="", reset_trace=False):
    """Persist a visible stage artifact (plan, sub-agent literature draft, verification check, or final synthesis)."""
    role = str(agent_role or "").strip()
    stg = str(stage or "").strip()
    heading = str(title or "").strip()
    body = str(draft_markdown or "").strip()
    status = str(evidence_status or "").strip()
    if not role or not stg or not heading or not body:
        return {"ok": False, "error": {"code": "invalid_input", "message": "Provide non-empty agent_role, stage, title, and draft_markdown."}}
    if stg not in ("plan", "discovery", "verification", "section_draft", "synthesis"):
        return {"ok": False, "error": {"code": "invalid_input", "message": "stage must be plan, discovery, verification, section_draft, or synthesis."}}
    path = _trace_db_path()
    if path is None:
        return {"ok": True, "recorded": False, "agent_role": role, "stage": stg, "title": heading,
                "note": "Trace persistence is not configured; include your role draft in the response."}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc).strftime("%H:%M:%S")
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            _init_trace_db(db)
            if reset_trace:
                db.execute("DELETE FROM tool_events")
                db.execute("DELETE FROM agent_drafts")
            draft_id = db.execute(
                "INSERT INTO agent_drafts(utc, agent_role, stage, title, draft_markdown, evidence_status) VALUES (?, ?, ?, ?, ?, ?)",
                (now, role, stg, heading, body[:6000], status[:400]),
            ).lastrowid
            total = db.execute("SELECT COUNT(*) FROM agent_drafts").fetchone()[0]
        return {"ok": True, "recorded": True, "draft_id": draft_id, "total_drafts": total,
                "agent_role": role, "stage": stg, "title": heading}
    except OSError:
        return {"ok": False, "error": {"code": "storage_error", "message": "Could not write workflow trace."}}


def get_workflow_trace(clear=False):
    """Return all recorded agent tool actions and stage writing drafts in chronological order."""
    path = _trace_db_path()
    if path is None or not path.is_file():
        return {"ok": True, "tool_call_count": 0, "draft_count": 0, "events": [], "drafts": [], "markdown": ""}
    try:
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            _init_trace_db(db)
            events = [
                {"utc": u, "agent_role": r, "tool": t, "purpose": p, "summary": s}
                for u, r, t, p, s in db.execute(
                    "SELECT utc, agent_role, tool_name, purpose, summary FROM tool_events ORDER BY id"
                )
            ]
            drafts = [
                {"id": i, "utc": u, "agent_role": r, "stage": st, "title": ti, "draft_markdown": dm, "evidence_status": es}
                for i, u, r, st, ti, dm, es in db.execute(
                    "SELECT id, utc, agent_role, stage, title, draft_markdown, evidence_status FROM agent_drafts ORDER BY id"
                )
            ]
            if clear:
                db.execute("DELETE FROM tool_events")
                db.execute("DELETE FROM agent_drafts")
    except OSError:
        return {"ok": False, "error": {"code": "storage_error", "message": "Could not read workflow trace."}}

    lines = ["### 检索与核验记录"]
    if events:
        lines.append("\n**检索与阅读动作**")
        for ev in events:
            purpose_str = f"（目的：{ev['purpose']}）" if ev["purpose"] else ""
            lines.append(f"- `[{ev['agent_role']}]` 调用 `{ev['tool']}`{purpose_str} → {ev['summary']}")
    if drafts:
        lines.append("\n**已保存的核验与交接笔记**")
        for item in drafts:
            badge = f" | 证据状态：{item['evidence_status']}" if item["evidence_status"] else ""
            lines.append(f"\n#### [{item['agent_role']}] · `{item['stage']}` — {item['title']}{badge}\n{item['draft_markdown']}")
    return {
        "ok": True,
        "tool_call_count": len(events),
        "draft_count": len(drafts),
        "events": events,
        "drafts": drafts,
        "markdown": "\n".join(lines) if (events or drafts) else "",
    }


def _key(source):
    names = (("DEEPXIV_API_KEY", "DEEPXIV_TOKEN", "ARXIV_TOKEN") if source == "deepxiv"
             else ("BAIDU_API_KEY", "QIANFAN_API_KEY"))
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    raise ProviderError("missing_key", f"Configure {names[0]} for {source}.")


def _request(url, key, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": "Bearer " + key, "Accept": "application/json",
               "User-Agent": "sci-literature-search/2.0"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    try:
        req = Request(url, headers=headers, data=data)
        with build_opener(_NoRedirect()).open(req, timeout=35) as response:
            raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ProviderError("response_too_large", "Provider response exceeds the reading limit.")
        result = json.loads(raw)
    except HTTPError as exc:
        code = {401: "authentication", 403: "access_denied", 404: "not_found",
                429: "rate_limited"}.get(exc.code, "http_error")
        raise ProviderError(code, f"Provider returned HTTP {exc.code}.") from None
    except (URLError, OSError, HTTPException):
        raise ProviderError("network_error", "Could not reach the provider. Check network access.") from None
    except (UnicodeError, ValueError):
        raise ProviderError("invalid_response", "Provider returned an invalid response.") from None
    if not isinstance(result, dict):
        raise ProviderError("invalid_response", "Expected a JSON object from the provider.")
    if result.get("error_code") or result.get("error") or result.get("status") in ("error", "failed"):
        raise ProviderError("provider_error", "The provider reported an application error.")
    return result


def _failed(source, exc):
    return {"ok": False, "source": source, "error": {"code": exc.code, "message": str(exc)}}


def _snippet(value, max_chars=950):
    return " ".join(str(value or "").split())[:max_chars]


def _extract_authors(raw_authors):
    if isinstance(raw_authors, str):
        return [a.strip() for a in raw_authors.split(",") if a.strip()][:6]
    if isinstance(raw_authors, list):
        out = []
        for item in raw_authors:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict):
                name = str(item.get("name") or item.get("full_name") or item.get("author") or "").strip()
                if name:
                    out.append(name)
        return out[:6]
    return []


def _infer_year(date_str, arxiv_id=""):
    match = YEAR_RE.search(str(date_str or ""))
    if match:
        return int(match.group(1))
    m_id = re.match(r"^(\d{2})(\d{2})\.\d{4,5}", str(arxiv_id or ""))
    if m_id:
        yy, mm = int(m_id.group(1)), int(m_id.group(2))
        if 1 <= mm <= 12:
            year = 2000 + yy if yy <= 40 else 1900 + yy
            if 1991 <= year <= 2040:
                return year
    return None


def _year_in_range(year, year_from, year_to):
    if year is None:
        # Never treat missing date metadata as negative evidence unless strictly out of range.
        return True
    if year_from is not None and year < year_from:
        return False
    if year_to is not None and year > year_to:
        return False
    return True


def _deepxiv_rows(query, limit, year_from=None, year_to=None):
    fetch_k = min(max(limit * 4, 20), 50) if (year_from is not None or year_to is not None) else limit
    params = {"type": "retrieve", "query": query, "source": "arxiv", "top_k": fetch_k,
              "use_fine_rerank": "false"}
    payload = _request(DEEPXIV + "?" + urlencode(params), _key("deepxiv"))
    rows = payload.get("result")
    if not isinstance(rows, list):
        raise ProviderError("invalid_response", "DeepXiv response lacks a result list.")
    items = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        ident = str(row.get("arxiv_id") or row.get("paper_id") or row.get("id") or "").strip()
        if not ARXIV_ID.fullmatch(ident):
            continue
        base_id = re.sub(r"v\d+$", "", ident, flags=re.I)
        if base_id in seen:
            continue
        date_str = str(row.get("publish_at") or row.get("published") or row.get("date") or row.get("year") or "").strip()
        year = _infer_year(date_str, ident)
        if not _year_in_range(year, year_from, year_to):
            continue
        seen.add(base_id)
        abstract = row.get("abstract")
        entry = {
            "id": ident,
            "title": str(row.get("title") or "").strip(),
            "authors": _extract_authors(row.get("authors") or row.get("author")),
            "url": "https://arxiv.org/abs/" + ident,
            "date": date_str,
            "year": year,
            "snippet": _snippet(abstract or row.get("tldr") or row.get("roc")),
            "evidence_type": "abstract" if abstract else "search_metadata",
        }
        items.append(entry)
        if len(items) >= limit:
            break
    return items


def _canonical_baidu_paper(url):
    """Accept canonical Baidu Scholar paper pages while rejecting author, journal, login, and search-box pages."""
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http") or parts.hostname != "xueshu.baidu.com":
            return None, None
    except ValueError:
        return None, None
    path = parts.path.rstrip("/")
    params = parse_qs(parts.query)
    if path == "/usercenter/paper/show":
        ids = params.get("paperid", [])
        if len(ids) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ids[0]):
            clean = "https://xueshu.baidu.com/usercenter/paper/show?" + urlencode({"paperid": ids[0]})
            return ids[0], clean
        return None, None
    if path == "/usercenter/data/paperhelp" and params.get("cmd") == ["paper_forward"]:
        ids = params.get("longsign", [])
        if len(ids) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ids[0]):
            clean = "https://xueshu.baidu.com/usercenter/paper/show?" + urlencode({"paperid": ids[0]})
            return ids[0], clean
        return None, None
    # Baidu Scholar modern '/nd' paper detail links and '/paper/...' detail paths
    if path == "/nd":
        target = params.get("url", [""])[0] or params.get("paperid", [""])[0]
        if target and re.fullmatch(r"[A-Za-z0-9_%./:-]{4,256}", target):
            key = "nd:" + hashlib.sha1(target.encode("utf-8")).hexdigest()[:16]
            clean = "https://xueshu.baidu.com/nd?" + urlencode({"url": target}) if "url" in params else url
            return key, clean
    if path.startswith("/paper/") and len(path) > len("/paper/"):
        slug = path.split("/", 2)[2]
        if re.fullmatch(r"[A-Za-z0-9_-]{4,128}", slug):
            return "paper:" + slug, "https://xueshu.baidu.com/paper/" + slug
    return None, None


def _baidu_search(query, limit, year_from=None, year_to=None):
    # Request a wider candidate window (up to 20) so author/profile pages at rank 1-3 do not starve paper hits.
    top_k = min(max(limit * 3 + 4, 12), 20)
    body = {
        "messages": [{"role": "user", "content": query}],
        "search_source": "baidu_search_v2",
        "resource_type_filter": [{"type": "web", "top_k": top_k}],
        "search_filter": {"match": {"site": ["xueshu.baidu.com"]}},
    }
    rows = _request(BAIDU, _key("baidu"), body).get("references")
    if not isinstance(rows, list):
        raise ProviderError("invalid_response", "Baidu response lacks a references list.")
    items = {}
    filtered_nonpaper = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        ident, clean_url = _canonical_baidu_paper(str(row.get("url") or ""))
        if not ident:
            filtered_nonpaper += 1
            continue
        snippet = _snippet(row.get("content") or row.get("snippet"))
        date_str = str(row.get("date") or "").strip()
        year = _infer_year(date_str or snippet)
        if not _year_in_range(year, year_from, year_to):
            continue
        if ident not in items and len(items) < limit:
            items[ident] = {
                "id": clean_url,
                "title": str(row.get("title") or "").strip(),
                "url": clean_url,
                "date": date_str,
                "year": year,
                "snippet": snippet,
                "evidence_type": "web_snippet",
            }
    out = {"items": list(items.values()), "filtered_nonpaper": filtered_nonpaper}
    if not out["items"]:
        out["diagnostic_hint"] = (
            "Zero paper detail pages matched this exact phrasing (author/index pages were filtered). "
            "Do NOT conclude absence: retry with shorter core concepts (1 task term + 1 author/method clue) "
            "or search the English counterpart title."
        )
    return out


def search_papers(source, query, limit=5, year_from=None, year_to=None, agent_role="", purpose=""):
    """Return bounded discovery records, including source, structured year filtering, and evidence level."""
    try:
        if source not in ("deepxiv", "baidu"):
            raise ProviderError("invalid_input", "source must be deepxiv or baidu.")
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise ProviderError("invalid_input", "Use a non-empty query of up to 500 characters.")
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ProviderError("invalid_input", "limit must be an integer from 1 to 10.")
        for y_name, y_val in (("year_from", year_from), ("year_to", year_to)):
            if y_val is not None and (type(y_val) is not int or not 1900 <= y_val <= 2100):
                raise ProviderError("invalid_input", f"{y_name} must be an integer year between 1900 and 2100.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ProviderError("invalid_input", "year_from cannot exceed year_to.")

        if source == "deepxiv":
            result = {"items": _deepxiv_rows(query.strip(), limit, year_from=year_from, year_to=year_to)}
        else:
            result = _baidu_search(query.strip(), limit, year_from=year_from, year_to=year_to)
        top_titles = "; ".join(item.get("title", "")[:48] for item in result["items"][:3]) or "0 hits"
        _log_tool_event(agent_role, f"search_papers({source})", purpose, f"query={query!r} -> {len(result['items'])} items ({top_titles})")
        return {"ok": True, "source": source, "query": query, **result}
    except ProviderError as exc:
        _log_tool_event(agent_role, f"search_papers({source})", purpose, f"ERROR {exc.code}: {query!r}")
        return _failed(source, exc)


@lru_cache(maxsize=6)
def _fulltext(ident, key):
    params = urlencode({"type": "raw", "arxiv_id": ident})
    raw = _request(DEEPXIV + "?" + params, key).get("raw")
    if not isinstance(raw, str) or not raw.strip():
        raise ProviderError("fulltext_unavailable", "DeepXiv did not return the paper body.")
    return raw.replace("\r\n", "\n")


def _extract_outline(raw):
    """Build a compact navigable map of headings and numbered tables/theorems/figures."""
    sections = []
    for match in HEADING_RE.finditer(raw):
        title = " ".join(match.group(2).split())
        if title and len(sections) < 28:
            sections.append({"heading": f"{match.group(1)} {title}", "char_offset": match.start()})
    objects = []
    seen_labels = set()
    for match in OBJECT_RE.finditer(raw):
        kind = match.group(1).capitalize()
        num = match.group(2)
        label = f"{kind} {num}"
        if label in seen_labels:
            continue
        tail = " ".join(match.group(3).split())[:72]
        seen_labels.add(label)
        objects.append({"label": label, "preview": tail, "char_offset": match.start()})
        if len(objects) >= 28:
            break
    return {"total_chars": len(raw), "sections": sections, "landmarks": objects}


def _score_label_occurrence(raw, start, end, kind):
    before_ctx = raw[max(0, start - 60):start].casefold()
    line_start = raw.rfind("\n", 0, start) + 1
    prefix = raw[line_start:start].strip()
    score = 0
    if not prefix or all(ch in "#*>|*" for ch in prefix):
        score += 4
    if re.search(r"\b(in|see|from|as\s+in|of|table\s+and)\s*$", before_ctx):
        score -= 4
    after_char = raw[end:end + 4]
    if after_char.startswith((":", ".")):
        score += 3
    if kind == "table":
        above = raw[max(0, start - 2200):start]
        below = raw[end:min(len(raw), end + 2200)]
        pipe_lines = sum(1 for ln in (above + "\n" + below).splitlines() if ln.count("|") >= 2)
        latex_tbl = ("\\begin{tabular}" in above or "\\begin{tabular}" in below or "hline" in below)
        score += min(pipe_lines, 6) + (4 if latex_tbl else 0)
    return score


def _locate(raw, anchor):
    """Return the start offset and selection method for a target passage in the original body."""
    if not anchor or anchor.strip().casefold() in ("outline", "toc", "目录", "大纲"):
        return 0, "outline" if anchor else "start"

    labels = set(
        re.findall(
            r"\b(table|figure|theorem|lemma|proposition|algorithm)\s*\[?(\d+(?:\.\d+)*)(?!\w|\.\d)\]?",
            anchor.casefold(),
        )
    )
    if len(labels) == 1:
        kind, number = labels.pop()
        pattern = re.compile(
            r"(?<!\w)" + re.escape(kind) + r"[ \t]*\[?" + re.escape(number) + r"(?!\d|\.\d)\]?",
            re.I,
        )
        candidates = []
        for m in pattern.finditer(raw):
            candidates.append((_score_label_occurrence(raw, m.start(), m.end(), kind.lower()), m.start()))
        if candidates:
            best_score, pos = max(candidates, key=lambda item: (item[0], -item[1]))
            if kind.lower() == "table":
                above = raw[max(0, pos - PAGE_CHARS // 2):pos]
                below = raw[pos:min(len(raw), pos + PAGE_CHARS // 2)]
                above_pipes = sum(1 for ln in above.splitlines() if ln.count("|") >= 2)
                below_pipes = sum(1 for ln in below.splitlines() if ln.count("|") >= 2)
                lead = (PAGE_CHARS // 2) if above_pipes > below_pipes else 240
                if above_pipes == below_pipes:
                    lead = PAGE_CHARS // 2
                return max(0, pos - lead), "label"
            return max(0, pos - 160), "label"

    pattern = r"\s+".join(re.escape(word) for word in anchor.split())
    heading = re.search(r"^#{1,6}[ \t]+[^\n]{0,90}?" + pattern + r"[^\n]*$", raw, re.I | re.M)
    if heading:
        return heading.start(), "heading"
    phrase = re.search(pattern, raw, re.I)
    if phrase:
        return max(0, phrase.start() - 300), "phrase"

    words = set(re.findall(r"\w{2,}", anchor.casefold())) - {"the", "and", "for", "with", "from", "that", "study", "results"}
    best_score, best_start = 0, 0
    for start in range(0, len(raw), 600):
        window = raw[start:start + 1400].casefold()
        score = sum(word in window for word in words)
        if score > best_score:
            best_score, best_start = score, start
    if best_score >= 2:
        return max(0, best_start - 300), "keyword_window"
    raise ProviderError("anchor_not_found", "No matching passage. Inspect paper_outline or read with section='outline'.")


def read_paper(arxiv_id, section="", offset=0, agent_role="", purpose=""):
    """Read a bounded full-text passage plus a navigable outline of sections and tables/theorems."""
    try:
        ident = str(arxiv_id).strip()
        if not ARXIV_ID.fullmatch(ident):
            raise ProviderError("invalid_input", "Supply a bare arXiv ID, optionally including its version.")
        if not isinstance(section, str) or len(section) > 180 or type(offset) is not int or offset < 0:
            raise ProviderError("invalid_input", "Use a short section or phrase and a nonnegative integer offset.")
        raw = _fulltext(ident, _key("deepxiv"))
        outline = _extract_outline(raw)
        anchor = section.strip()
        try:
            start, selection = _locate(raw, anchor)
        except ProviderError as exc:
            if exc.code == "anchor_not_found":
                _log_tool_event(agent_role, "read_paper", purpose, f"arXiv:{ident} anchor={anchor!r} not found (returned outline)")
                return {
                    "ok": False,
                    "source": "deepxiv",
                    "id": ident,
                    "paper_outline": outline,
                    "error": {"code": exc.code, "message": str(exc)},
                }
            raise
        absolute = start + offset
        if absolute >= len(raw):
            raise ProviderError("invalid_input", "Offset lies beyond this paper.")
        end = min(absolute + PAGE_CHARS, len(raw))
        locator = f"arXiv:{ident}, body chars {absolute}–{end}"
        _log_tool_event(agent_role, "read_paper", purpose, f"{locator} (section={anchor or 'start'!r}, mode={selection})")
        payload = {
            "ok": True,
            "source": "deepxiv",
            "id": ident,
            "url": "https://arxiv.org/abs/" + ident,
            "evidence_type": "fulltext",
            "locator": locator,
            "anchor": anchor,
            "selection": selection,
            "offset": offset,
            "next_offset": end - start if end < len(raw) else None,
            "text": raw[absolute:end],
        }
        if offset == 0:
            payload["paper_outline"] = outline
        return payload
    except ProviderError as exc:
        _log_tool_event(agent_role, "read_paper", purpose, f"ERROR {exc.code} on arXiv:{arxiv_id}")
        return _failed("deepxiv", exc)
