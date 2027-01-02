import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from dotenv import load_dotenv
from tavily import TavilyClient

from src.eval_tavily import evaluate_tavily_sources

load_dotenv()

TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "").strip()
OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "").strip()
CONTACT_EMAIL = os.getenv("OPENALEX_EMAIL", "researcher@example.com").strip()

DATA_DIR = Path("data")
SEARCH_RESULTS_PATH = DATA_DIR / "scholarly_search_hits.jsonl"
AUDIT_LOG_PATH = DATA_DIR / "audit_log.jsonl"

DOI_REGEX = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")

# Targeted queries covering your required grades, frequencies (50-60 Hz, MHz, RF), and routes (rolling, LPBF)
DEFAULT_QUERIES = [
    '("ferritic stainless steel" OR "AISI 430" OR "AISI 409") ("magnetic permeability" OR "core loss") ("50 Hz" OR "60 Hz" OR "high frequency" OR "MHz")',
    '("martensitic stainless steel" OR "AISI 410" OR "AISI 420" OR "17-4 PH") ("magnetic properties" OR "coercivity" OR "permeability") ("rolling" OR "laser powder bed fusion" OR "LPBF")',
    '("Invar" OR "Fe-36Ni" OR "Permalloy" OR "Fe-Ni alloy") ("complex permeability" OR "core loss" OR "skin depth") ("MHz" OR "radiofrequency" OR "RF" OR "high frequency")',
    '("Permalloy" OR "Fe-Ni" OR "ferritic stainless") ("laser powder bed fusion" OR "additive manufacturing") ("magnetic" OR "permeability" OR "coercivity")',
]


def append_audit_event(record: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with AUDIT_LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def reconstruct_openalex_abstract(inverted_index: dict[str, list[int]] | None) -> str:
    """Rebuilds plain-text abstract from OpenAlex abstract_inverted_index."""
    if not inverted_index:
        return ""
    pos_to_word: dict[int, str] = {}
    for word, positions in inverted_index.items():
        for pos in positions:
            pos_to_word[pos] = word
    return " ".join(pos_to_word[i] for i in sorted(pos_to_word))


def normalize_doi(raw_doi: str | None) -> str | None:
    if not raw_doi:
        return None
    cleaned = raw_doi.strip().removeprefix("https://doi.org").removeprefix("http://doi.org")
    match = DOI_REGEX.search(cleaned)
    return match.group(1).rstrip(".,;)") if match else cleaned


def search_openalex(query: str, per_page: int = 15) -> list[dict[str, Any]]:
    """Queries OpenAlex /works for peer-reviewed journal articles."""
    url = "https://api." + "openalex.org/works"
    params: dict[str, Any] = {
        "search": query,
        "filter": "type:article",
        "per_page": per_page,
        "select": "id,doi,display_name,publication_year,primary_location,open_access,abstract_inverted_index",
        "mailto": CONTACT_EMAIL,
    }
    if OPENALEX_API_KEY:
        params["api_key"] = OPENALEX_API_KEY

    hits: list[dict[str, Any]] = []
    with httpx.Client(timeout=30.0) as client:
        resp = client.get(url, params=params)
        resp.raise_for_status()
        works = resp.json().get("results", [])

    for w in works:
        doi = normalize_doi(w.get("doi"))
        title = w.get("display_name") or "Untitled"
        year = w.get("publication_year")
        abstract = reconstruct_openalex_abstract(w.get("abstract_inverted_index"))
        oa_url = (w.get("open_access") or {}).get("oa_url")
        venue = ((w.get("primary_location") or {}).get("source") or {}).get("display_name")

        uncertainties = []
        if not doi:
            uncertainties.append("Missing DOI in OpenAlex metadata.")
        if not abstract:
            uncertainties.append("Abstract missing in OpenAlex; only title/metadata available.")

        rec = {
            "source_origin": "openalex",
            "source_identifier": doi or w.get("id", title),
            "doi": doi,
            "title": title,
            "publication_year": year,
            "venue": venue,
            "oa_url": oa_url,
            "abstract": abstract,
            "inspection_scope": "title_abstract_only",
            "uncertainties": uncertainties,
        }
        hits.append(rec)

        append_audit_event(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "step": "search_openalex",
                "source_origin": "openalex",
                "source_identifier": rec["source_identifier"],
                "doi": doi,
                "title": title,
                "publication_year": year,
                "inspection_scope": "title_abstract_only",
                "decision": "queued_for_screening",
                "exclusion_or_inclusion_reason": f"Retrieved from OpenAlex for query: {query[:80]}...",
                "uncertainties": uncertainties,
                "confidence": "medium",
            }
        )
    return hits


def search_crossref(query: str, rows: int = 15) -> list[dict[str, Any]]:
    """Queries Crossref /works for journal-article metadata and DOI verification."""
    url = "https://crossref.org"
    headers = {"User-Agent": f"MagneticPropsAgent/1.0 (mailto:{CONTACT_EMAIL})"}
    params = {
        "query.bibliographic": query,
        "filter": "type:journal-article",
        "select": "DOI,title,published,container-title,abstract",
        "rows": rows,
        "sort": "relevance",
        "order": "desc",
    }

    hits: list[dict[str, Any]] = []
    with httpx.Client(timeout=30.0, headers=headers) as client:
        resp = client.get(url, params=params)
        resp.raise_for_status()
        items = resp.json().get("message", {}).get("items", [])

    for item in items:
        doi = normalize_doi(item.get("DOI"))
        title_list = item.get("title") or []
        title = title_list[0] if title_list else "Untitled"
        date_parts = ((item.get("published") or {}).get("date-parts") or [[None]])[0]
        year = date_parts[0] if date_parts else None
        venue = (item.get("container-title") or [None])[0]
        raw_abstract = re.sub(r"<[^>]+>", " ", item.get("abstract") or "").strip()

        uncertainties = []
        if not raw_abstract:
            uncertainties.append("Crossref record has no abstract; full text or DOI lookup needed.")

        rec = {
            "source_origin": "crossref",
            "source_identifier": doi or title,
            "doi": doi,
            "title": title,
            "publication_year": year,
            "venue": venue,
            "abstract": raw_abstract,
            "inspection_scope": "title_abstract_only",
            "uncertainties": uncertainties,
        }
        hits.append(rec)

        append_audit_event(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "step": "search_crossref",
                "source_origin": "crossref",
                "source_identifier": rec["source_identifier"],
                "doi": doi,
                "title": title,
                "publication_year": year,
                "inspection_scope": "title_abstract_only",
                "decision": "queued_for_screening",
                "exclusion_or_inclusion_reason": f"Retrieved peer-reviewed journal record from Crossref.",
                "uncertainties": uncertainties,
                "confidence": "medium",
            }
        )
    return hits


def verify_doi_via_crossref(doi: str) -> dict[str, Any] | None:
    """Enriches or validates a single DOI via Crossref /works/{doi}."""
    clean = normalize_doi(doi)
    if not clean:
        return None
    url = f"https://crossref.org{quote(clean, safe='/')}"
    headers = {"User-Agent": f"MagneticPropsAgent/1.0 (mailto:{CONTACT_EMAIL})"}
    with httpx.Client(timeout=20.0, headers=headers) as client:
        resp = client.get(url)
        if resp.status_code != 200:
            return None
        return resp.json().get("message")

def search_tavily_with_eval(
    query: str,
    max_results: int = 8,
    min_preferred_ratio: float = 0.60,
) -> dict[str, Any]:
    """
    Runs a Tavily web search, evaluates domain quality via `evaluate_tavily_sources`,
    and logs the PASS/FAIL Markdown report into the audit log.
    """
    if not TAVILY_API_KEY:
        print("[Tavily] TAVILY_API_KEY missing in .env; skipping Tavily search.")
        return {"passed": False, "eval_markdown": "Skipped: missing TAVILY_API_KEY", "hits": []}

    tavily = TavilyClient(api_key=TAVILY_API_KEY)
    raw_response = tavily.search(
        query=query,
        search_depth="advanced",
        max_results=max_results,
    )

    passed, eval_md = evaluate_tavily_sources(
        raw_response, min_preferred_ratio=min_preferred_ratio
    )
    print(f"\n[Tavily Eval] Query: {query[:70]}... -> {'PASS' if passed else 'FAIL'}")

    hits: list[dict[str, Any]] = []
    for item in raw_response.get("results", []):
        url = item.get("url", "")
        title = item.get("title", "Untitled")
        snippet = item.get("content", "")
        doi_match = DOI_REGEX.search(f"{url} {snippet}")
        doi = doi_match.group(1).rstrip(".,;)") if doi_match else None

        rec = {
            "source_origin": "tavily_web",
            "source_identifier": doi or url,
            "doi": doi,
            "url": url,
            "title": title,
            "abstract": snippet,
            "inspection_scope": "title_abstract_only",
            "tavily_eval_passed": passed,
            "uncertainties": [] if passed else ["Retrieved during Tavily batch below preferred-domain threshold."],
        }
        hits.append(rec)

    append_audit_event(
        {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "step": "search_tavily_with_eval",
            "source_origin": "tavily_web",
            "source_identifier": query,
            "decision": "include_batch" if passed else "needs_human_review",
            "exclusion_or_inclusion_reason": f"Tavily domain evaluation {'PASSED' if passed else 'FAILED'}.",
            "eval_markdown": eval_md,
            "uncertainties": [] if passed else ["Preferred scholarly domain ratio below threshold; verify sources."],
            "confidence": "high" if passed else "low",
        }
    )

    return {"passed": passed, "eval_markdown": eval_md, "hits": hits}


def run_multi_source_search(queries: list[str] | None = None) -> list[dict[str, Any]]:
    """Runs OpenAlex, Crossref, and evaluated Tavily searches and deduplicates by DOI/title."""
    active_queries = queries or DEFAULT_QUERIES
    all_hits: list[dict[str, Any]] = []
    eval_reports: list[str] = []

    for q in active_queries:
        print(f"\n--- Searching: {q[:85]} ---")
        all_hits.extend(search_openalex(q, per_page=10))
        all_hits.extend(search_crossref(q, rows=10))
        tavily_out = search_tavily_with_eval(q, max_results=6)
        all_hits.extend(tavily_out["hits"])
        eval_reports.append(f"#### Query: `{q}`\n{tavily_out['eval_markdown']}")

    # Deduplicate by lowercase DOI (or normalized title when DOI is absent)
    seen_keys: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for item in all_hits:
        key = (item.get("doi") or item.get("title", "")).strip().lower()
        if key and key not in seen_keys:
            seen_keys.add(key)
            deduped.append(item)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with SEARCH_RESULTS_PATH.open("w", encoding="utf-8") as f:
        for rec in deduped:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    eval_report_path = DATA_DIR / "tavily_eval_report.md"
    eval_report_path.write_text("\n\n---\n\n".join(eval_reports), encoding="utf-8")

    print(f"\nSaved {len(deduped)} unique candidate records to {SEARCH_RESULTS_PATH}")
    print(f"Saved embeddable Tavily evaluation report to {eval_report_path}")
    return deduped


if __name__ == "__main__":
    run_multi_source_search()

