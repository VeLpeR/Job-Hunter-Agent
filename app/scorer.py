"""Job-to-resume suitability scoring (0-100) with LLM rubric and deterministic fallback."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from app.config import Settings, get_settings
from app.llm_client import call_llm_json
from app.resume_parser import SKILL_CATALOG


def _extract_jd_skills(job: dict[str, Any]) -> list[str]:
    text = f"{job.get('title', '')} {' '.join(job.get('tags') or [])} {job.get('description', '')}".lower()
    found: list[str] = []
    for skill in SKILL_CATALOG:
        pattern = r"(?<![a-z0-9])" + re.escape(skill) + r"(?![a-z0-9])"
        if re.search(pattern, text):
            found.append(skill)
    return found


def _classify_verdict(score: int) -> tuple[str, bool]:
    if score >= 95:
        return ("apply_as_is", False)
    if score >= 75:
        return ("update_resume", True)
    return ("low_match", True)


def _heuristic_score_job(profile: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    candidate_skills = {s.lower() for s in profile.get("skills", [])}
    jd_skills = _extract_jd_skills(job)

    title_lower = job.get("title", "").lower()
    role_titles = [r.get("title", "").lower() for r in profile.get("recommended_roles", [])]
    role_queries = [r.get("search_query", "").lower() for r in profile.get("recommended_roles", [])]

    # 1. Skill overlap (up to 55 pts)
    if jd_skills:
        matched = [s for s in jd_skills if s in candidate_skills]
        missing = [s for s in jd_skills if s not in candidate_skills]
        skill_ratio = len(matched) / len(jd_skills)
        skill_pts = skill_ratio * 55.0
    else:
        matched = []
        missing = []
        skill_pts = 35.0

    # 2. Title / role alignment (up to 30 pts)
    title_pts = 10.0
    for rq in role_queries + role_titles:
        tokens = [t for t in re.split(r"[\s,/()-]+", rq) if len(t) >= 3]
        if not tokens:
            continue
        overlap = sum(1 for t in tokens if t in title_lower)
        if overlap > 0:
            title_pts = max(title_pts, min(30.0, 14.0 + (overlap / len(tokens)) * 16.0))

    # 3. Seniority & keyword density in description (up to 15 pts)
    desc_lower = job.get("description", "").lower()
    years = float(profile.get("years_experience", 1.0) or 1.0)
    seniority_pts = 12.0
    if any(w in title_lower for w in ("staff", "principal", "director", "architect")) and years < 5:
        seniority_pts = 4.0
    elif "senior" in title_lower and years < 3:
        seniority_pts = 6.0
    elif any(w in title_lower for w in ("junior", "intern", "entry")) and years > 6:
        seniority_pts = 8.0

    # Bonus for extra candidate skills appearing in JD body
    extra_hits = sum(1 for s in candidate_skills if s in desc_lower)
    bonus = min(5.0, extra_hits * 0.8)

    raw_score = int(round(min(99.0, max(20.0, skill_pts + title_pts + seniority_pts + bonus))))
    verdict, needs_update = _classify_verdict(raw_score)

    if raw_score >= 95:
        reason = f"Excellent alignment ({len(matched)}/{max(1, len(jd_skills))} JD skills matched) and strong role fit."
    elif raw_score >= 75:
        gap_note = f" Missing/unhighlighted keywords: {', '.join(missing[:4])}." if missing else ""
        reason = f"Strong core fit ({len(matched)} matched skills); tailoring your resume phrasing can push this above 95.{gap_note}"
    else:
        gap_note = f" Key gaps: {', '.join(missing[:5])}." if missing else ""
        reason = f"Partial fit based on current resume skills.{gap_note}"

    return {
        "score": raw_score,
        "verdict": verdict,
        "needs_resume_update": needs_update,
        "matched_skills": matched[:12],
        "missing_skills": missing[:10],
        "score_reason": reason,
        "scoring_mode": "heuristic",
    }


def _llm_score_batch(
    profile: dict[str, Any],
    jobs_batch: list[dict[str, Any]],
    cfg: Settings,
) -> dict[str, dict[str, Any]]:
    system_prompt = (
        "You are a strict, realistic ATS & technical hiring evaluator. "
        "Score how well the candidate's resume profile fits each job from 0 to 100:\n"
        "- 95-100: Candidate meets almost every core requirement directly; ready to apply with current resume.\n"
        "- 75-94: Strong match, but resume needs minor tailoring/keyword alignment to highlight relevant experience.\n"
        "- 0-74: Missing several core requirements or wrong seniority/domain.\n"
        "Return strict JSON: {\"results\": [{\"job_id\": string, \"score\": int, "
        "\"matched_skills\": [string], \"missing_skills\": [string], \"score_reason\": string}]}"
    )

    compact_profile = {
        "years_experience": profile.get("years_experience"),
        "seniority": profile.get("seniority"),
        "skills": profile.get("skills", [])[:35],
        "summary": profile.get("summary", ""),
        "experience_bullets": profile.get("experience_bullets", [])[:10],
    }
    compact_jobs = [
        {
            "job_id": j["job_id"],
            "title": j["title"],
            "company": j["company"],
            "location": j["location"],
            "tags": j.get("tags", []),
            "description": j.get("description", "")[:1800],
        }
        for j in jobs_batch
    ]

    user_prompt = (
        f"Candidate Profile:\n{compact_profile}\n\n"
        f"Jobs to Score:\n{compact_jobs}"
    )

    data = call_llm_json(system_prompt, user_prompt, settings=cfg, timeout=50)
    mapped: dict[str, dict[str, Any]] = {}
    if isinstance(data, dict):
        for item in data.get("results", []):
            jid = item.get("job_id")
            if not jid:
                continue
            score = max(0, min(100, int(item.get("score", 50))))
            verdict, needs_update = _classify_verdict(score)
            mapped[jid] = {
                "score": score,
                "verdict": verdict,
                "needs_resume_update": needs_update,
                "matched_skills": item.get("matched_skills", [])[:12],
                "missing_skills": item.get("missing_skills", [])[:10],
                "score_reason": item.get("score_reason", ""),
                "scoring_mode": "llm",
            }
    return mapped


def score_jobs(
    profile: dict[str, Any],
    jobs: list[dict[str, Any]],
    max_llm_jobs: int = 30,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """Score all fetched jobs against the candidate profile and sort highest score first."""
    cfg = settings or get_settings()
    if not jobs:
        return []

    # First compute fast heuristic baseline for all jobs
    scored_map: dict[str, dict[str, Any]] = {}
    for job in jobs:
        scored_map[job["job_id"]] = _heuristic_score_job(profile, job)

    # If LLM is configured, refine top `max_llm_jobs` candidates in small parallel batches
    if cfg.llm_provider != "heuristic":
        top_jobs = sorted(
            jobs,
            key=lambda j: scored_map[j["job_id"]]["score"],
            reverse=True,
        )[:max_llm_jobs]

        batches = [top_jobs[i : i + 6] for i in range(0, len(top_jobs), 6)]
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(_llm_score_batch, profile, batch, cfg) for batch in batches]
            for fut in as_completed(futures):
                try:
                    llm_scores = fut.result()
                    scored_map.update(llm_scores)
                except Exception:
                    # Keep heuristic score on transient LLM errors
                    pass

    enriched: list[dict[str, Any]] = []
    for job in jobs:
        merged = dict(job)
        merged.update(scored_map[job["job_id"]])
        enriched.append(merged)

    enriched.sort(key=lambda j: (j["score"], j["posted_at"]), reverse=True)
    return enriched
