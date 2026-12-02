"""FastAPI backend for Job Hunter Agent."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import BASE_DIR, get_settings, save_env_updates
from app.job_sources import fetch_recent_jobs
from app.resume_parser import analyze_resume, extract_text_from_file
from app.scorer import score_jobs
from app.storage import (
    get_applied_jobs_map,
    get_job_from_latest,
    get_latest_resume,
    get_latest_run,
    get_resume,
    get_tailored_resume,
    init_db,
    mark_job_applied,
    save_resume,
    save_search_run,
    save_tailored_resume,
    unmark_job_applied,
)
from app.tailor import (
    markdown_to_docx_bytes,
    markdown_to_pdf_bytes,
    tailor_resume_for_job,
)

STATIC_DIR = BASE_DIR / "static"

@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="Job Hunter Agent", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class SearchRequest(BaseModel):
    resume_id: int | None = None
    queries: list[str] = Field(default_factory=list)
    max_age_days: int = Field(default=5, ge=1, le=30)
    location: str = ""
    remote_only: bool = False
    exclude_restricted_remote: bool = True
    include_india_boards: bool = True
    min_score: int = Field(default=60, ge=0, le=100)
    custom_boards: list[str] = Field(default_factory=list)


class AppliedRequest(BaseModel):
    apply_url: str = ""
    title: str = ""
    company: str = ""


class TailorRequest(BaseModel):
    resume_id: int | None = None
    force: bool = False


class ExportRequest(BaseModel):
    markdown_text: str
    format: str = "pdf"
    filename: str = "tailored_resume"


class SettingsUpdateRequest(BaseModel):
    GEMINI_API_KEY: str | None = None
    GEMINI_MODEL: str | None = None
    OPENAI_API_KEY: str | None = None
    OPENAI_BASE_URL: str | None = None
    OPENAI_MODEL: str | None = None
    RAPIDAPI_KEY: str | None = None
    ADZUNA_APP_ID: str | None = None
    ADZUNA_APP_KEY: str | None = None
    ADZUNA_COUNTRY: str | None = None


def _mask(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 8:
        return "****"
    return f"{val[:4]}...{val[-4:]}"


def _settings_summary() -> dict[str, Any]:
    cfg = get_settings()
    return {
        "llm_provider": cfg.llm_provider,
        "gemini_configured": bool(cfg.gemini_api_key),
        "gemini_model": cfg.gemini_model,
        "gemini_key_masked": _mask(cfg.gemini_api_key),
        "openai_configured": bool(cfg.openai_api_key),
        "openai_base_url": cfg.openai_base_url,
        "openai_model": cfg.openai_model,
        "jsearch_configured": bool(cfg.rapidapi_key),
        "adzuna_configured": bool(cfg.adzuna_app_id and cfg.adzuna_app_key),
        "adzuna_country": cfg.adzuna_country,
    }


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/state")
def get_state() -> dict[str, Any]:
    resume = get_latest_resume()
    latest_run = get_latest_run()
    if latest_run and latest_run.get("jobs"):
        latest_run["jobs"] = [j for j in latest_run["jobs"] if int(j.get("score", 0)) >= 60]
    return {
        "settings": _settings_summary(),
        "resume": resume,
        "latest_run": latest_run,
    }


@app.post("/api/settings")
def update_settings(payload: SettingsUpdateRequest) -> dict[str, Any]:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    save_env_updates(updates)
    return {"ok": True, "settings": _settings_summary()}


@app.post("/api/resume/analyze")
async def upload_and_analyze_resume(
    file: UploadFile | None = File(default=None),
    resume_text: str = Form(default=""),
) -> dict[str, Any]:
    if file is not None and file.filename:
        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        extracted = extract_text_from_file(file.filename, raw_bytes)
        filename = Path(file.filename).name
    elif resume_text.strip():
        extracted = resume_text.strip()
        filename = "pasted_resume.txt"
    else:
        raise HTTPException(status_code=400, detail="Please upload a resume file or paste resume text.")

    try:
        profile = analyze_resume(extracted)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    resume_id = save_resume(filename=filename, raw_text=extracted, profile=profile)
    return {
        "resume_id": resume_id,
        "filename": filename,
        "raw_text": extracted,
        "profile": profile,
    }


@app.post("/api/jobs/search")
def search_and_score_jobs(req: SearchRequest) -> dict[str, Any]:
    resume_row = get_resume(req.resume_id) if req.resume_id else get_latest_resume()
    if not resume_row:
        raise HTTPException(status_code=400, detail="Please upload and analyze a resume first.")

    profile = resume_row["profile"]
    queries = [q.strip() for q in req.queries if q.strip()]
    if not queries:
        queries = [
            r.get("search_query", "")
            for r in profile.get("recommended_roles", [])[:3]
            if r.get("search_query")
        ]
    if not queries:
        queries = ["Software Engineer"]

    raw_jobs, source_reports = fetch_recent_jobs(
        queries=queries,
        max_age_days=req.max_age_days,
        preferred_location=req.location,
        remote_only=req.remote_only,
        exclude_restricted_remote=req.exclude_restricted_remote,
        include_india_boards=req.include_india_boards,
        custom_boards=req.custom_boards,
    )
    scored_all = score_jobs(profile=profile, jobs=raw_jobs)
    applied_map = get_applied_jobs_map()
    scored = []
    for j in scored_all:
        if int(j.get("score", 0)) < req.min_score:
            continue
        j["applied"] = j["job_id"] in applied_map
        j["applied_at"] = applied_map.get(j["job_id"])
        scored.append(j)

    run_id = save_search_run(
        resume_id=resume_row["id"],
        queries=queries,
        max_age_days=req.max_age_days,
        location=req.location,
        remote_only=req.remote_only,
        source_reports=source_reports,
        jobs=scored,
    )

    counts = {
        "total": len(scored),
        "filtered_below_min": len(scored_all) - len(scored),
        "apply_as_is": sum(1 for j in scored if j["score"] >= 95),
        "update_resume": sum(1 for j in scored if 75 <= j["score"] < 95),
        "moderate_match": sum(1 for j in scored if 60 <= j["score"] < 75),
        "applied": sum(1 for j in scored if j.get("applied")),
    }

    return {
        "run_id": run_id,
        "queries": queries,
        "max_age_days": req.max_age_days,
        "source_reports": source_reports,
        "counts": counts,
        "jobs": scored,
    }


@app.post("/api/jobs/{job_id}/applied")
def mark_applied(job_id: str, req: AppliedRequest) -> dict[str, Any]:
    applied_at = mark_job_applied(
        job_id=job_id,
        apply_url=req.apply_url,
        title=req.title,
        company=req.company,
    )
    return {"ok": True, "job_id": job_id, "applied": True, "applied_at": applied_at}


@app.delete("/api/jobs/{job_id}/applied")
def unmark_applied(job_id: str) -> dict[str, Any]:
    unmark_job_applied(job_id)
    return {"ok": True, "job_id": job_id, "applied": False, "applied_at": None}


@app.post("/api/jobs/{job_id}/tailor")
def tailor_for_job(job_id: str, req: TailorRequest) -> dict[str, Any]:
    job = get_job_from_latest(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found in latest search results.")

    resume_row = get_resume(req.resume_id) if req.resume_id else get_latest_resume()
    if not resume_row:
        raise HTTPException(status_code=400, detail="No resume found.")

    if not req.force:
        cached = get_tailored_resume(job_id)
        if cached:
            return {"job": job, "tailored": cached, "cached": True}

    tailored = tailor_resume_for_job(
        resume_text=resume_row["raw_text"],
        profile=resume_row["profile"],
        job=job,
    )
    save_tailored_resume(job_id=job_id, resume_id=resume_row["id"], tailored=tailored)
    return {"job": job, "tailored": tailored, "cached": False}


@app.post("/api/tailor/export")
def export_tailored_resume(req: ExportRequest) -> Response:
    safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in req.filename).strip("_") or "tailored_resume"
    fmt = req.format.lower().strip()
    if fmt == "docx":
        data = markdown_to_docx_bytes(req.markdown_text)
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}.docx"'},
        )
    if fmt == "pdf":
        data = markdown_to_pdf_bytes(req.markdown_text)
        return Response(
            content=data,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}.pdf"'},
        )
    raise HTTPException(status_code=400, detail="Unsupported export format. Use 'pdf' or 'docx'.")
