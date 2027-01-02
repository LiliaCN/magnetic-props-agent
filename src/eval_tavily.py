from urllib.parse import urlparse

DEFAULT_PREFERRED_DOMAINS = [
    "sciencedirect.com",
    "https://springer.com",
    "ieeexplore.ieee.org",
    "aip.scitation.org",
    "pubs.aip.org",
    "nature.com",
    "wiley.com",
    "https://wiley.com",
    "mdpi.com",
    "iopscience.iop.org",
    "arxiv.org",
    "doi.org",
]


def evaluate_tavily_sources(
    tavily_response: dict,
    preferred_domains: list[str] | None = None,
    min_preferred_ratio: float = 0.60,
) -> tuple[bool, str]:
    """
    Objective component-level check on Tavily search output.
    Returns (passed: bool, markdown_summary: str).
    """
    domains = [d.lower().lstrip(".") for d in (preferred_domains or DEFAULT_PREFERRED_DOMAINS)]
    results = tavily_response.get("results", [])
    total = len(results)

    if total == 0:
        md = (
            "### Tavily Source Quality Evaluation: **FAIL**\n"
            "- **Preferred vs. Total Sources:** `0 / 0` (`0.0%`)\n"
            "- **Threshold:** `>= {:.0%}`\n"
            "- **Details:** No search results returned.\n"
        ).format(min_preferred_ratio)
        return False, md

    matched_rows: list[str] = []
    unmatched_rows: list[str] = []

    for item in results:
        url = item.get("url", "")
        title = item.get("title", "Untitled")
        netloc = urlparse(url).netloc.lower()
        is_preferred = any(netloc == d or netloc.endswith(f".{d}") for d in domains)

        if is_preferred:
            matched_rows.append(f"- [PASS] `{netloc}` — [{title}]({url})")
        else:
            unmatched_rows.append(f"- [NON-PREFERRED] `{netloc or 'invalid-url'}` — [{title}]({url})")

    preferred_count = len(matched_rows)
    ratio = preferred_count / total
    passed = ratio >= min_preferred_ratio
    status_label = "PASS" if passed else "FAIL"

    md_lines = [
        f"### Tavily Source Quality Evaluation: **{status_label}**",
        f"- **Preferred vs. Total Sources:** `{preferred_count} / {total}` (`{ratio:.1%}`)",
        f"- **Required Threshold:** `{min_preferred_ratio:.0%}`",
        "",
        "**Retrieved Domain Breakdown:**",
        *matched_rows,
        *unmatched_rows,
    ]
    return passed, "\n".join(md_lines)
