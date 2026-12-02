"""Unit and API integration tests for Job Hunter Agent."""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.job_sources import fetch_recent_jobs
from app.main import app
from app.resume_parser import analyze_resume, extract_text_from_file
from app.scorer import score_jobs
from app.storage import init_db
from app.tailor import markdown_to_docx_bytes, markdown_to_pdf_bytes, tailor_resume_for_job

SAMPLE_RESUME = """
Alex Rivera
alex@example.com | +1-555-0100 | Remote
SUMMARY
Senior Python Backend Engineer with 4+ years building FastAPI, PostgreSQL, Redis, and Docker services.
SKILLS
Python, FastAPI, Django, PostgreSQL, Redis, Docker, REST API, Git, Linux, Pytest, CI/CD
EXPERIENCE
- Built high-throughput FastAPI microservices with PostgreSQL and Redis.
- Containerized Python services using Docker and automated CI/CD with GitHub Actions.
"""


def test_resume_analysis_and_docx_roundtrip() -> None:
    profile = analyze_resume(SAMPLE_RESUME)
    assert profile["candidate_name"] == "Alex Rivera"
    assert "python" in [s.lower() for s in profile["skills"]]
    assert len(profile["recommended_roles"]) >= 1
    top_role = profile["recommended_roles"][0]
    assert "title" in top_role and top_role["confidence"] >= 50

    # Verify DOCX export & extraction roundtrip
    docx_bytes = markdown_to_docx_bytes("# Alex Rivera\n## Skills\n- Python\n- FastAPI\n")
    extracted = extract_text_from_file("resume.docx", docx_bytes)
    assert "Alex Rivera" in extracted
    assert "FastAPI" in extracted

    # Verify PDF export generates valid PDF header
    pdf_bytes = markdown_to_pdf_bytes("# Alex Rivera\n## Summary\nPython Backend Engineer")
    assert pdf_bytes.startswith(b"%PDF")


def test_date_filtering_remote_scope_and_scoring() -> None:
    now = datetime.now(timezone.utc)
    mock_jobs = [
        {
            "title": "Python Backend Developer",
            "company": "FastCloud",
            "location": "Remote - Worldwide",
            "remote": True,
            "source": "Remotive",
            "apply_url": "https://example.com/jobs/1",
            "posted_dt": now - timedelta(days=2),
            "salary": "$120k",
            "description": "Worldwide remote role. Looking for Python, FastAPI, PostgreSQL, Redis, Docker, REST API engineer.",
            "tags": ["python", "fastapi"],
        },
        {
            "title": "Old Python Role",
            "company": "LegacyCorp",
            "location": "Bengaluru, India",
            "remote": False,
            "source": "Greenhouse",
            "apply_url": "https://example.com/jobs/old",
            "posted_dt": now - timedelta(days=10),
            "salary": "",
            "description": "Python FastAPI role posted 10 days ago.",
            "tags": ["python"],
        },
        {
            "title": "Senior Python & Kubernetes Engineer",
            "company": "ScaleOps",
            "location": "Bengaluru, India",
            "remote": False,
            "source": "Greenhouse",
            "apply_url": "https://example.com/jobs/2",
            "posted_dt": now - timedelta(days=4),
            "salary": "",
            "description": "Based in India. Need Python, FastAPI, Docker, Kubernetes, Terraform, AWS, GraphQL.",
            "tags": ["python", "kubernetes"],
        },
        {
            "title": "Python Platform Engineer",
            "company": "USOnlyCorp",
            "location": "Remote",
            "remote": True,
            "source": "RemoteOK",
            "apply_url": "https://example.com/jobs/us-only",
            "posted_dt": now - timedelta(days=1),
            "salary": "",
            "description": "Remote role. Must be located in the United States and authorized to work in the US. US only.",
            "tags": ["python"],
        },
    ]

    with (
        patch("app.job_sources._fetch_jobspy", return_value=[]),
        patch("app.job_sources._fetch_remotive", return_value=mock_jobs[:2]),
        patch("app.job_sources._fetch_remoteok", return_value=mock_jobs[2:]),
        patch("app.job_sources._fetch_arbeitnow", return_value=[]),
        patch("app.job_sources._fetch_jobicy", return_value=[]),
        patch("app.job_sources._fetch_himalayas", return_value=[]),
    ):
        recent, reports = fetch_recent_jobs(
            queries=["Python Backend Developer"],
            max_age_days=5,
            preferred_location="India",
            exclude_restricted_remote=True,
            include_india_boards=False,
        )

    urls = [j["apply_url"] for j in recent]
    assert "https://example.com/jobs/1" in urls
    assert "https://example.com/jobs/2" in urls
    assert "https://example.com/jobs/old" not in urls
    assert "https://example.com/jobs/us-only" not in urls
    assert len(reports) >= 5

    profile = analyze_resume(SAMPLE_RESUME)
    scored = score_jobs(profile, recent)
    assert len(scored) == 2
    assert scored[0]["score"] >= scored[1]["score"]
    assert all(0 <= j["score"] <= 100 for j in scored)

    # Tailoring check on lower-scored job
    tailored = tailor_resume_for_job(SAMPLE_RESUME, profile, scored[1])
    assert tailored["estimated_new_score"] >= scored[1]["score"]
    assert "Alex Rivera" in tailored["tailored_resume_markdown"]


def test_fastapi_end_to_end_min_score_and_applied(tmp_path, monkeypatch) -> None:
    import app.storage as storage
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test.db")
    init_db()
    now = datetime.now(timezone.utc)
    mock_jobs = [
        {
            "title": "Python Backend Developer",
            "company": "NovaAI",
            "location": "Bengaluru, India",
            "remote": False,
            "source": "Greenhouse",
            "apply_url": "https://example.com/apply/nova",
            "posted_dt": now - timedelta(days=1),
            "salary": "",
            "description": "Build REST APIs with Python, FastAPI, PostgreSQL, Docker, and Kubernetes.",
            "tags": ["python", "fastapi", "kubernetes"],
        },
        {
            "title": "Senior Principal Java & Rust Architect (Python nice-to-have)",
            "company": "MismatchCorp",
            "location": "Bengaluru, India",
            "remote": False,
            "source": "Greenhouse",
            "apply_url": "https://example.com/apply/low",
            "posted_dt": now - timedelta(days=1),
            "salary": "",
            "description": "Requires Rust, Java, C++, Scala, Snowflake, Airflow, Terraform, AWS, GCP, GraphQL, Kafka, Ruby.",
            "tags": ["java", "rust", "scala", "kafka"],
        },
    ]

    with TestClient(app) as client:
        r1 = client.post("/api/resume/analyze", data={"resume_text": SAMPLE_RESUME})
        assert r1.status_code == 200
        resume_id = r1.json()["resume_id"]

        with (
            patch("app.job_sources._fetch_jobspy", return_value=[]),
            patch("app.job_sources._fetch_remotive", return_value=mock_jobs),
            patch("app.job_sources._fetch_remoteok", return_value=[]),
            patch("app.job_sources._fetch_arbeitnow", return_value=[]),
            patch("app.job_sources._fetch_jobicy", return_value=[]),
            patch("app.job_sources._fetch_himalayas", return_value=[]),
            patch("app.scorer._llm_score_batch", return_value={}),
        ):
            r2 = client.post(
                "/api/jobs/search",
                json={
                    "resume_id": resume_id,
                    "queries": ["Python Backend Developer"],
                    "max_age_days": 5,
                    "location": "India",
                    "include_india_boards": False,
                    "min_score": 60,
                },
            )
        assert r2.status_code == 200
        jobs = r2.json()["jobs"]
        assert len(jobs) == 1
        assert jobs[0]["score"] >= 60
        job_id = jobs[0]["job_id"]

        # Mark applied & verify persistence in /api/state
        ra = client.post(
            f"/api/jobs/{job_id}/applied",
            json={"apply_url": jobs[0]["apply_url"], "title": jobs[0]["title"], "company": jobs[0]["company"]},
        )
        assert ra.status_code == 200 and ra.json()["applied"] is True

        rs = client.get("/api/state")
        assert rs.status_code == 200
        assert rs.json()["latest_run"]["jobs"][0]["applied"] is True

        # Undo applied
        ru = client.delete(f"/api/jobs/{job_id}/applied")
        assert ru.status_code == 200 and ru.json()["applied"] is False

        r3 = client.post(f"/api/jobs/{job_id}/tailor", json={"resume_id": resume_id})
        assert r3.status_code == 200
        md = r3.json()["tailored"]["tailored_resume_markdown"]
        assert len(md) > 50

        r4 = client.post("/api/tailor/export", json={"markdown_text": md, "format": "pdf", "filename": "test"})
        assert r4.status_code == 200
        assert r4.content.startswith(b"%PDF")
