"""Multi-source job fetcher supporting public APIs, ATS boards, and optional aggregators."""

from __future__ import annotations

import hashlib
import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from app.config import Settings, get_settings

USER_AGENT = "JobHunterAgent/1.0 (+local-assistant)"


def _clean_html(raw: str | None) -> str:
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "html.parser")
    text = soup.get_text(separator="\n")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(lines)


def _parse_datetime(value: Any) -> datetime | None:
    if value is None or value == "" or str(value).strip().lower() in ("nan", "nat", "none"):
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, 12, 0, 0, tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc)

    raw = str(value).strip()
    if raw.isdigit():
        return _parse_datetime(int(raw))

    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S GMT"):
        try:
            dt = datetime.strptime(raw, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            continue
    return None


def _format_age_label(posted_dt: datetime, now: datetime) -> str:
    delta = now - posted_dt
    hours = max(0, int(delta.total_seconds() // 3600))
    if hours < 2:
        return "Just now"
    if hours < 24:
        return f"{hours}h ago"
    days = hours // 24
    return "1d ago" if days == 1 else f"{days}d ago"


def _make_job_id(apply_url: str, company: str, title: str) -> str:
    key = (apply_url.strip().lower() or f"{company.strip().lower()}::{title.strip().lower()}")
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


GENERIC_ROLE_WORDS = {"developer", "engineer", "programmer", "specialist", "lead", "senior", "junior", "mid", "staff", "software"}


def _has_token(text_lower: str, tok: str) -> bool:
    if len(tok) <= 3:
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(tok) + r"(?![a-z0-9])", text_lower))
    return tok in text_lower


def _matches_query_terms(text: str, title: str, tags: list[str], queries: list[str]) -> bool:
    if not queries:
        return True
    title_and_tags = f"{title} {' '.join(tags)}".lower()
    title_lower = title.lower()
    lower = text.lower()
    for q in queries:
        tokens = [t for t in re.split(r"[\s,/|()-]+", q.lower()) if len(t) >= 2]
        if not tokens:
            continue
        core_tokens = [t for t in tokens if t not in GENERIC_ROLE_WORDS]
        if core_tokens:
            # Specialization query (e.g. "Python Backend Developer", "AI Engineer LLM")
            if any(_has_token(title_lower, tok) for tok in core_tokens):
                return True
            if all(_has_token(title_and_tags, tok) for tok in core_tokens):
                return True
            hits = sum(1 for tok in tokens if _has_token(lower, tok))
            if hits >= max(2, (len(tokens) + 1) // 2) and any(_has_token(lower, tok) for tok in core_tokens):
                return True
        else:
            # Generic query like "Software Engineer" -> require match in title or tags
            if all(_has_token(title_and_tags, tok) for tok in tokens):
                return True
    return False


INDIA_TECH_BOARDS: list[str] = [
    "greenhouse:zscaler",
    "greenhouse:mongodb",
    "lever:meesho",
    "greenhouse:databricks",
    "greenhouse:stripe",
    "greenhouse:rubrik",
    "greenhouse:gitlab",
    "greenhouse:twilio",
    "greenhouse:elastic",
    "lever:cred",
    "ashby:openai",
    "greenhouse:coinbase",
    "greenhouse:groww",
    "greenhouse:coursera",
    "greenhouse:figma",
    "smartrecruiters:Freshworks",
]

INDIA_LOC_MARKERS = (
    "india", "bengaluru", "bangalore", "mumbai", "hyderabad", "pune",
    "delhi", "new delhi", "gurugram", "gurgaon", "noida", "chennai",
    "kolkata", "ahmedabad", "kochi", "jaipur", "indore", "chandigarh",
    "thiruvananthapuram", "coimbatore", "vadodara", "nagpur", "bhubaneswar",
    "surat", "lucknow", "thane", "mohali",
)

RESTRICTED_LOC_MARKERS = (
    "us only", "usa only", "united states", "u.s.", "canada", "uk", "united kingdom",
    "london", "germany", "berlin", "munich", "france", "paris", "spain", "madrid",
    "netherlands", "amsterdam", "poland", "warsaw", "europe", "emea", "latam",
    "north america", "south america", "australia", "sydney", "melbourne", "brazil",
    "mexico", "argentina", "colombia", "ireland", "dublin", "switzerland", "zurich",
    "austin", "san francisco", "new york", "seattle", "boston", "chicago",
    "california", "texas", "florida", ", us", ", usa", ", ca", ", ny", ", tx", ", wa", ", uk", ", de",
)

RESTRICTED_JD_PHRASES = (
    "us only", "u.s. only", "usa only", "united states only",
    "must be located in the united states", "must be located in the us",
    "must be based in the us", "must be based in the united states",
    "must reside in the us", "must reside in the united states",
    "authorized to work in the united states", "authorized to work in the us",
    "work authorization in the us", "u.s. citizens", "us citizens only",
    "europe only", "eu only", "uk only", "canada only", "north america only",
    "americas only", "latam only", "emea only", "must be based in europe",
    "must be based in the uk", "must reside in europe", "must reside in canada",
)

WORLDWIDE_PHRASES = (
    "worldwide", "anywhere in the world", "work from anywhere",
    "global remote", "fully distributed", "from anywhere", "any country",
)


def _classify_geo_scope(
    location: str,
    is_remote: bool,
    description: str,
    title: str = "",
) -> tuple[str, str]:
    """Classify a job's real geographic applicability."""
    loc_lower = location.lower()
    title_lower = title.lower()
    desc_lower = description[:2500].lower()

    if any(m in loc_lower for m in INDIA_LOC_MARKERS):
        return ("india", f"🇮🇳 {location[:34]}" if location else "🇮🇳 India")

    loc_restricted = any(m in loc_lower for m in RESTRICTED_LOC_MARKERS) or any(
        m in title_lower for m in ("- uk", "(uk)", "- us", "(us)", "- usa", "(usa)", "- germany", "- canada")
    )
    if loc_restricted:
        if is_remote or "remote" in loc_lower:
            return ("restricted_remote", f"⚠ Region-Locked ({location[:24]})")
        return ("onsite_other", f"📍 {location[:30]}")

    # Only infer India from JD text when location wasn't already another country
    if any(p in desc_lower for p in ("based in india", "located in india", "india remote", "work from india")):
        return ("india", f"🇮🇳 {location[:34]}" if location else "🇮🇳 India")

    jd_restricted = any(p in desc_lower for p in RESTRICTED_JD_PHRASES)
    explicit_worldwide = any(w in loc_lower for w in WORLDWIDE_PHRASES) or any(w in desc_lower for w in WORLDWIDE_PHRASES)

    if jd_restricted and not explicit_worldwide:
        if is_remote or "remote" in loc_lower:
            return ("restricted_remote", f"⚠ Region-Locked ({location[:24]})")
        return ("onsite_other", f"📍 {location[:30]}")

    if explicit_worldwide and (is_remote or "remote" in loc_lower):
        return ("worldwide", "🌍 Worldwide Remote")

    if (is_remote or "remote" in loc_lower) and any(k in loc_lower for k in ("apac", "asia")):
        return ("apac_remote", f"🌏 {location[:30]}")

    if is_remote or "remote" in loc_lower:
        return ("ambiguous_remote", "⚠ Unverified Remote")

    return ("onsite_other", f"📍 {location[:30]}")


def _matches_location_and_scope(
    location: str,
    geo_scope: str,
    is_remote: bool,
    preferred_location: str,
    remote_only: bool,
    exclude_restricted_remote: bool,
) -> bool:
    if remote_only and not is_remote and "remote" not in location.lower():
        return False

    if exclude_restricted_remote and geo_scope in ("restricted_remote", "ambiguous_remote"):
        return False

    pref = preferred_location.strip().lower()
    if not pref or pref in ("any", "all", "global", "worldwide"):
        return True
    if pref == "remote":
        if exclude_restricted_remote:
            return geo_scope in ("worldwide", "apac_remote", "india") and (is_remote or "remote" in location.lower())
        return is_remote or "remote" in location.lower()

    if pref in ("india", "in") or any(m in pref for m in INDIA_LOC_MARKERS):
        if geo_scope == "india":
            return True if pref in ("india", "in") else (pref in location.lower() or "india" in location.lower())
        if geo_scope in ("worldwide", "apac_remote"):
            return True
        if not exclude_restricted_remote and geo_scope == "ambiguous_remote":
            return True
        return False

    # Other specific country/city entered by user
    if geo_scope == "worldwide":
        return True
    return pref in location.lower()


def _fetch_remotive(queries: list[str]) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    # Query primary search term plus general feed for broad coverage
    search_terms = list(dict.fromkeys([q for q in queries[:2] if q] + [""]))
    seen_urls: set[str] = set()
    for term in search_terms:
        params = {"limit": 100}
        if term:
            params["search"] = term
        resp = requests.get(
            "https://remotive.com/api/remote-jobs",
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=15,
        )
        resp.raise_for_status()
        for item in resp.json().get("jobs", []):
            url = item.get("url") or ""
            if url in seen_urls:
                continue
            seen_urls.add(url)
            jobs.append(
                {
                    "title": item.get("title", ""),
                    "company": item.get("company_name", "Unknown"),
                    "location": item.get("candidate_required_location") or "Remote",
                    "remote": True,
                    "source": "Remotive",
                    "apply_url": url,
                    "posted_dt": _parse_datetime(item.get("publication_date")),
                    "salary": item.get("salary") or "",
                    "description": _clean_html(item.get("description")),
                    "tags": item.get("tags") or [],
                }
            )
    return jobs


def _fetch_remoteok() -> list[dict[str, Any]]:
    resp = requests.get(
        "https://remoteok.com/api",
        headers={"User-Agent": USER_AGENT},
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()
    jobs: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict) or not item.get("position"):
            continue
        url = item.get("apply_url") or item.get("url") or ""
        if url.startswith("/"):
            url = f"https://remoteok.com{url}"
        salary = ""
        if item.get("salary_min") or item.get("salary_max"):
            salary = f"${item.get('salary_min', '')} - ${item.get('salary_max', '')}".strip(" -$")
        jobs.append(
            {
                "title": item.get("position", ""),
                "company": item.get("company", "Unknown"),
                "location": item.get("location") or "Remote",
                "remote": True,
                "source": "RemoteOK",
                "apply_url": url,
                "posted_dt": _parse_datetime(item.get("date") or item.get("epoch")),
                "salary": salary,
                "description": _clean_html(item.get("description")),
                "tags": item.get("tags") or [],
            }
        )
    return jobs


def _fetch_arbeitnow() -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for page in (1, 2):
        resp = requests.get(
            "https://www.arbeitnow.com/api/job-board-api",
            params={"page": page},
            headers={"User-Agent": USER_AGENT},
            timeout=15,
        )
        resp.raise_for_status()
        for item in resp.json().get("data", []):
            jobs.append(
                {
                    "title": item.get("title", ""),
                    "company": item.get("company_name", "Unknown"),
                    "location": item.get("location") or ("Remote" if item.get("remote") else "Unspecified"),
                    "remote": bool(item.get("remote")),
                    "source": "Arbeitnow",
                    "apply_url": item.get("url", ""),
                    "posted_dt": _parse_datetime(item.get("created_at")),
                    "salary": "",
                    "description": _clean_html(item.get("description")),
                    "tags": item.get("tags") or [],
                }
            )
    return jobs


def _fetch_jobicy() -> list[dict[str, Any]]:
    resp = requests.get(
        "https://jobicy.com/api/v2/remote-jobs",
        params={"count": 50},
        headers={"User-Agent": USER_AGENT},
        timeout=15,
    )
    resp.raise_for_status()
    jobs: list[dict[str, Any]] = []
    for item in resp.json().get("jobs", []):
        salary = ""
        if item.get("salaryMin") or item.get("salaryMax"):
            curr = item.get("salaryCurrency") or "USD"
            salary = f"{curr} {item.get('salaryMin', '')}-{item.get('salaryMax', '')}".strip("-")
        industry = item.get("jobIndustry") or []
        if isinstance(industry, str):
            industry = [industry]
        jobs.append(
            {
                "title": item.get("jobTitle", ""),
                "company": item.get("companyName", "Unknown"),
                "location": item.get("jobGeo") or "Remote",
                "remote": True,
                "source": "Jobicy",
                "apply_url": item.get("url", ""),
                "posted_dt": _parse_datetime(item.get("pubDate")),
                "salary": salary,
                "description": _clean_html(item.get("jobDescription") or item.get("jobExcerpt")),
                "tags": industry,
            }
        )
    return jobs


def _fetch_himalayas() -> list[dict[str, Any]]:
    resp = requests.get(
        "https://himalayas.app/jobs/api",
        params={"limit": 50},
        headers={"User-Agent": USER_AGENT},
        timeout=15,
    )
    resp.raise_for_status()
    jobs: list[dict[str, Any]] = []
    for item in resp.json().get("jobs", []):
        locs = item.get("locationRestrictions") or []
        loc_str = ", ".join(locs) if locs else "Remote"
        salary = ""
        if item.get("minSalary") or item.get("maxSalary"):
            curr = item.get("currency") or "USD"
            salary = f"{curr} {item.get('minSalary', '')}-{item.get('maxSalary', '')}".strip("-")
        jobs.append(
            {
                "title": item.get("title", ""),
                "company": item.get("companyName", "Unknown"),
                "location": loc_str,
                "remote": True,
                "source": "Himalayas",
                "apply_url": item.get("applicationLink") or item.get("guid") or "",
                "posted_dt": _parse_datetime(item.get("pubDate")),
                "salary": salary,
                "description": _clean_html(item.get("description") or item.get("excerpt")),
                "tags": item.get("categories") or [],
            }
        )
    return jobs


def _parse_ats_target(raw_target: str) -> tuple[str, str]:
    """Identify ATS provider ('greenhouse' | 'lever' | 'ashby') and company slug."""
    cleaned = raw_target.strip().rstrip("/")
    if not cleaned:
        return ("", "")
    if ":" in cleaned and not cleaned.startswith("http"):
        provider, slug = cleaned.split(":", 1)
        return (provider.strip().lower(), slug.strip())
    if cleaned.startswith("http"):
        parsed = urlparse(cleaned)
        host = parsed.netloc.lower()
        parts = [p for p in parsed.path.split("/") if p]
        if not parts:
            return ("", "")
        if "greenhouse.io" in host:
            return ("greenhouse", parts[0])
        if "lever.co" in host:
            return ("lever", parts[0])
        if "ashbyhq.com" in host:
            return ("ashby", parts[0])
        if "smartrecruiters.com" in host:
            return ("smartrecruiters", parts[0])
    return ("greenhouse", cleaned)


def _fetch_ats_board(target: str) -> list[dict[str, Any]]:
    provider, slug = _parse_ats_target(target)
    if not provider or not slug:
        return []

    jobs: list[dict[str, Any]] = []
    if provider == "greenhouse":
        url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        resp.raise_for_status()
        for item in resp.json().get("jobs", []):
            loc = (item.get("location") or {}).get("name", "Unspecified")
            jobs.append(
                {
                    "title": item.get("title", ""),
                    "company": slug.replace("-", " ").title(),
                    "location": loc,
                    "remote": "remote" in loc.lower(),
                    "source": f"Greenhouse ({slug})",
                    "apply_url": item.get("absolute_url", ""),
                    "posted_dt": _parse_datetime(item.get("first_published") or item.get("updated_at")),
                    "salary": "",
                    "description": _clean_html(item.get("content")),
                    "tags": [d.get("name", "") for d in item.get("departments", []) if d.get("name")],
                }
            )
    elif provider == "lever":
        url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        resp.raise_for_status()
        for item in resp.json():
            cats = item.get("categories") or {}
            loc = cats.get("location") or "Unspecified"
            jobs.append(
                {
                    "title": item.get("text", ""),
                    "company": slug.replace("-", " ").title(),
                    "location": loc,
                    "remote": "remote" in loc.lower() or str(item.get("workplaceType", "")).lower() == "remote",
                    "source": f"Lever ({slug})",
                    "apply_url": item.get("hostedUrl") or item.get("applyUrl") or "",
                    "posted_dt": _parse_datetime(item.get("createdAt")),
                    "salary": "",
                    "description": _clean_html(item.get("descriptionPlain") or item.get("description")),
                    "tags": [v for v in (cats.get("team"), cats.get("department")) if v],
                }
            )
    elif provider == "ashby":
        url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        resp.raise_for_status()
        for item in resp.json().get("jobs", []):
            loc = item.get("location") or "Unspecified"
            jobs.append(
                {
                    "title": item.get("title", ""),
                    "company": slug.replace("-", " ").title(),
                    "location": loc,
                    "remote": bool(item.get("isRemote")) or "remote" in loc.lower(),
                    "source": f"Ashby ({slug})",
                    "apply_url": item.get("jobUrl") or item.get("applyUrl") or "",
                    "posted_dt": _parse_datetime(item.get("publishedAt")),
                    "salary": "",
                    "description": _clean_html(item.get("descriptionPlain") or item.get("descriptionHtml")),
                    "tags": [v for v in (item.get("department"), item.get("team")) if v],
                }
            )
    elif provider == "smartrecruiters":
        url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=50"
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        resp.raise_for_status()
        for item in resp.json().get("content", []):
            loc_obj = item.get("location") or {}
            loc_parts = [p for p in (loc_obj.get("city"), loc_obj.get("region"), loc_obj.get("country")) if p]
            loc = ", ".join(loc_parts) or "Unspecified"
            is_rem = bool(loc_obj.get("remote")) or "remote" in loc.lower()
            ref = item.get("ref") or ""
            job_id_sr = item.get("id") or ""
            apply_url = f"https://jobs.smartrecruiters.com/{slug}/{job_id_sr}" if job_id_sr else ref
            jobs.append(
                {
                    "title": item.get("name", ""),
                    "company": (item.get("company") or {}).get("name") or slug,
                    "location": loc,
                    "remote": is_rem,
                    "source": f"SmartRecruiters ({slug})",
                    "apply_url": apply_url,
                    "posted_dt": _parse_datetime(item.get("releasedDate")),
                    "salary": "",
                    "description": f"{item.get('name', '')} at {slug}. Department: {(item.get('department') or {}).get('label', '')}. Experience: {(item.get('experienceLevel') or {}).get('label', '')}.",
                    "tags": [v for v in ((item.get("department") or {}).get("label"), (item.get("function") or {}).get("label")) if v],
                }
            )
    return jobs


def _fetch_jobspy(queries: list[str], max_age_days: int, preferred_location: str) -> list[dict[str, Any]]:
    """Fetch fresh postings from Naukri and Indeed via python-jobspy."""
    from jobspy import scrape_jobs

    pref = preferred_location.strip() or "India"
    is_india = pref.lower() in ("india", "in") or any(m in pref.lower() for m in INDIA_LOC_MARKERS)
    sites = ["naukri", "indeed"] if is_india else ["indeed"]
    country_indeed = "India" if is_india else "USA"
    hours_old = max_age_days * 24

    search_terms = [q for q in queries[:3] if q] or ["Software Engineer"]
    jobs: list[dict[str, Any]] = []

    for term in search_terms:
        try:
            df = scrape_jobs(
                site_name=sites,
                search_term=term,
                location=pref,
                results_wanted=25,
                hours_old=hours_old,
                country_indeed=country_indeed,
                verbose=0,
            )
        except Exception:
            continue

        if df is None or df.empty:
            continue

        for _, row in df.iterrows():
            title = str(row.get("title") or "").strip()
            url = str(row.get("job_url_direct") or row.get("job_url") or "").strip()
            if not title or not url or url.lower() == "nan":
                continue

            company = str(row.get("company") or "Unknown").strip()
            if company.lower() == "nan":
                company = "Unknown"
            location = str(row.get("location") or pref).strip()
            if location.lower() == "nan":
                location = pref

            site_name = str(row.get("site") or "Web").strip().title()
            raw_skills = str(row.get("skills") or "")
            tags = [s.strip() for s in raw_skills.split(",") if s.strip() and s.strip().lower() != "nan"]

            desc = str(row.get("description") or "").strip()
            if desc.lower() == "nan":
                desc = ""
            if not desc or len(desc) < 80:
                exp_range = str(row.get("experience_range") or "").strip()
                wfh = str(row.get("work_from_home_type") or "").strip()
                bits = [title, company, location]
                if exp_range and exp_range.lower() != "nan":
                    bits.append(f"Experience: {exp_range}")
                if wfh and wfh.lower() != "nan":
                    bits.append(f"Work Mode: {wfh}")
                if tags:
                    bits.append(f"Skills: {', '.join(tags)}")
                desc = "\n".join(bits) + ("\n" + desc if desc else "")

            wfh_lower = str(row.get("work_from_home_type") or "").lower()
            is_rem = bool(row.get("is_remote")) if str(row.get("is_remote")).lower() not in ("nan", "none", "") else False
            if "remote" in location.lower() or "remote" in wfh_lower or "work from home" in wfh_lower:
                is_rem = True

            salary = ""
            min_amt = row.get("min_amount")
            max_amt = row.get("max_amount")
            curr = str(row.get("currency") or "").strip()
            if str(min_amt).lower() not in ("nan", "none", "") or str(max_amt).lower() not in ("nan", "none", ""):
                salary = f"{'' if curr == 'nan' else curr} {'' if str(min_amt)=='nan' else min_amt}-{'' if str(max_amt)=='nan' else max_amt}".strip(" -")

            posted_dt = _parse_datetime(row.get("date_posted"))
            if posted_dt is None:
                posted_dt = datetime.now(timezone.utc)

            jobs.append(
                {
                    "title": title,
                    "company": company,
                    "location": location,
                    "remote": is_rem,
                    "source": site_name,
                    "apply_url": url,
                    "posted_dt": posted_dt,
                    "salary": salary,
                    "description": desc,
                    "tags": tags,
                }
            )
    return jobs


def _fetch_jsearch(queries: list[str], max_age_days: int, location: str, cfg: Settings) -> list[dict[str, Any]]:
    if not cfg.rapidapi_key:
        return []
    date_posted = "3days" if max_age_days <= 3 else "week"
    jobs: list[dict[str, Any]] = []
    for q in queries[:2]:
        query_str = f"{q} in {location}" if location and location.lower() not in ("any", "all", "remote") else q
        resp = requests.get(
            "https://jsearch.p.rapidapi.com/search",
            headers={
                "X-RapidAPI-Key": cfg.rapidapi_key,
                "X-RapidAPI-Host": "jsearch.p.rapidapi.com",
            },
            params={"query": query_str, "page": "1", "num_pages": "1", "date_posted": date_posted},
            timeout=20,
        )
        resp.raise_for_status()
        for item in resp.json().get("data", []):
            loc_parts = [p for p in (item.get("job_city"), item.get("job_state"), item.get("job_country")) if p]
            loc_str = ", ".join(loc_parts) or ("Remote" if item.get("job_is_remote") else "Unspecified")
            jobs.append(
                {
                    "title": item.get("job_title", ""),
                    "company": item.get("employer_name", "Unknown"),
                    "location": loc_str,
                    "remote": bool(item.get("job_is_remote")),
                    "source": f"JSearch ({item.get('job_publisher') or 'Web'})",
                    "apply_url": item.get("job_apply_link") or item.get("job_google_link") or "",
                    "posted_dt": _parse_datetime(item.get("job_posted_at_datetime_utc") or item.get("job_posted_at_timestamp")),
                    "salary": "",
                    "description": item.get("job_description") or "",
                    "tags": [],
                }
            )
    return jobs


def _fetch_adzuna(queries: list[str], max_age_days: int, cfg: Settings) -> list[dict[str, Any]]:
    if not (cfg.adzuna_app_id and cfg.adzuna_app_key):
        return []
    jobs: list[dict[str, Any]] = []
    for q in queries[:2]:
        url = f"https://api.adzuna.com/v1/api/jobs/{cfg.adzuna_country}/search/1"
        resp = requests.get(
            url,
            params={
                "app_id": cfg.adzuna_app_id,
                "app_key": cfg.adzuna_app_key,
                "results_per_page": 30,
                "what": q,
                "max_days_old": max_age_days,
                "content-type": "application/json",
            },
            timeout=20,
        )
        resp.raise_for_status()
        for item in resp.json().get("results", []):
            loc = (item.get("location") or {}).get("display_name", "Unspecified")
            salary = ""
            if item.get("salary_min") or item.get("salary_max"):
                salary = f"{int(item.get('salary_min') or 0)} - {int(item.get('salary_max') or 0)}"
            jobs.append(
                {
                    "title": item.get("title", ""),
                    "company": (item.get("company") or {}).get("display_name", "Unknown"),
                    "location": loc,
                    "remote": "remote" in loc.lower() or "remote" in item.get("title", "").lower(),
                    "source": "Adzuna",
                    "apply_url": item.get("redirect_url", ""),
                    "posted_dt": _parse_datetime(item.get("created")),
                    "salary": salary,
                    "description": item.get("description") or "",
                    "tags": [(item.get("category") or {}).get("label", "")],
                }
            )
    return jobs


def fetch_recent_jobs(
    queries: list[str],
    max_age_days: int = 7,
    preferred_location: str = "",
    remote_only: bool = False,
    exclude_restricted_remote: bool = True,
    include_india_boards: bool = True,
    custom_boards: list[str] | None = None,
    settings: Settings | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Fetch jobs across public sources + configured ATS boards + optional aggregators,
    filtered strictly to jobs posted within `max_age_days`.

    Returns (jobs, source_reports).
    """
    cfg = settings or get_settings()
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=max_age_days)
    clean_queries = [q.strip() for q in queries if q and q.strip()]

    tasks: dict[str, Any] = {
        "Naukri & Indeed": lambda: _fetch_jobspy(clean_queries, max_age_days, preferred_location),
        "Remotive": lambda: _fetch_remotive(clean_queries),
        "RemoteOK": _fetch_remoteok,
        "Arbeitnow": _fetch_arbeitnow,
        "Jobicy": _fetch_jobicy,
        "Himalayas": _fetch_himalayas,
    }
    board_targets: list[str] = []
    if include_india_boards:
        board_targets.extend(INDIA_TECH_BOARDS)
    for b in custom_boards or []:
        if b.strip() and b.strip() not in board_targets:
            board_targets.append(b.strip())

    for board in board_targets:
        tasks[f"Board:{board}"] = (lambda target=board: _fetch_ats_board(target))
    if cfg.rapidapi_key:
        tasks["JSearch"] = lambda: _fetch_jsearch(clean_queries, max_age_days, preferred_location, cfg)
    if cfg.adzuna_app_id and cfg.adzuna_app_key:
        tasks["Adzuna"] = lambda: _fetch_adzuna(clean_queries, max_age_days, cfg)

    raw_jobs: list[dict[str, Any]] = []
    source_reports: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=10) as pool:
        future_map = {pool.submit(fn): name for name, fn in tasks.items()}
        for future in as_completed(future_map):
            name = future_map[future]
            try:
                batch = future.result()
                raw_jobs.extend(batch)
                source_reports.append({"source": name, "status": "ok", "fetched": len(batch)})
            except Exception as exc:
                source_reports.append({"source": name, "status": "error", "error": str(exc), "fetched": 0})

    deduped: dict[str, dict[str, Any]] = {}
    for item in raw_jobs:
        title = (item.get("title") or "").strip()
        apply_url = (item.get("apply_url") or "").strip()
        if not title or not apply_url:
            continue

        posted_dt = item.get("posted_dt")
        if posted_dt is None or posted_dt < cutoff:
            continue

        company = (item.get("company") or "Unknown").strip()
        location = (item.get("location") or "Unspecified").strip()
        is_remote = bool(item.get("remote"))
        desc = item.get("description") or ""
        geo_scope, geo_label = _classify_geo_scope(location, is_remote, desc, title=title)

        if not _matches_location_and_scope(
            location=location,
            geo_scope=geo_scope,
            is_remote=is_remote,
            preferred_location=preferred_location,
            remote_only=remote_only,
            exclude_restricted_remote=exclude_restricted_remote,
        ):
            continue

        tags = [t for t in (item.get("tags") or []) if t]
        searchable = f"{title} {' '.join(tags)} {desc[:600]}"
        if clean_queries and not _matches_query_terms(searchable, title, tags, clean_queries):
            continue

        job_id = _make_job_id(apply_url, company, title)
        if job_id in deduped:
            continue

        deduped[job_id] = {
            "job_id": job_id,
            "title": title,
            "company": company,
            "location": location,
            "remote": is_remote,
            "geo_scope": geo_scope,
            "geo_label": geo_label,
            "source": item.get("source", "Web"),
            "apply_url": apply_url,
            "posted_at": posted_dt.isoformat(),
            "posted_age_label": _format_age_label(posted_dt, now),
            "salary": item.get("salary", ""),
            "description": desc[:8000],
            "tags": tags[:12],
        }

    results = sorted(deduped.values(), key=lambda j: j["posted_at"], reverse=True)
    return results, source_reports
