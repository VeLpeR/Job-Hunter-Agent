"""Resume text extraction and structured role-fit analysis."""

from __future__ import annotations

import io
import re
from typing import Any

from docx import Document
from pypdf import PdfReader

from app.llm_client import call_llm_json

# Curated skill & role taxonomy used for fast deterministic fallback & keyword boosting
SKILL_CATALOG: list[str] = [
    "python", "javascript", "typescript", "java", "c++", "c#", "go", "golang", "rust", "sql",
    "fastapi", "django", "flask", "node.js", "express", "react", "next.js", "vue", "angular",
    "html", "css", "tailwind", "postgresql", "mysql", "mongodb", "redis", "sqlite", "elasticsearch",
    "docker", "kubernetes", "aws", "gcp", "azure", "terraform", "ci/cd", "github actions", "linux",
    "git", "rest api", "graphql", "microservices", "kafka", "rabbitmq", "celery",
    "machine learning", "deep learning", "pytorch", "tensorflow", "scikit-learn", "nlp", "llm",
    "langchain", "rag", "openai", "gemini", "huggingface", "whisper", "ffmpeg", "opencv",
    "pandas", "numpy", "spark", "airflow", "dbt", "snowflake", "power bi", "tableau", "excel",
    "playwright", "selenium", "pytest", "jest", "cypress", "figma", "product management",
    "agile", "scrum", "jira", "data analysis", "data engineering", "devops", "sre", "cybersecurity",
]

ROLE_PROFILES: list[dict[str, Any]] = [
    {
        "title": "Backend Engineer (Python / APIs)",
        "keywords": ["python", "fastapi", "django", "flask", "sql", "postgresql", "rest api", "docker", "redis", "microservices"],
        "search_query": "Python Backend Developer",
    },
    {
        "title": "AI / LLM Engineer",
        "keywords": ["llm", "python", "rag", "langchain", "openai", "gemini", "pytorch", "huggingface", "nlp", "fastapi", "machine learning"],
        "search_query": "AI Engineer LLM",
    },
    {
        "title": "Full Stack Developer",
        "keywords": ["javascript", "typescript", "react", "next.js", "node.js", "python", "sql", "html", "css", "rest api"],
        "search_query": "Full Stack Developer",
    },
    {
        "title": "Frontend Developer (React / TypeScript)",
        "keywords": ["react", "typescript", "javascript", "next.js", "vue", "angular", "html", "css", "tailwind", "figma"],
        "search_query": "Frontend React Developer",
    },
    {
        "title": "Data Scientist / ML Engineer",
        "keywords": ["python", "machine learning", "deep learning", "pytorch", "tensorflow", "scikit-learn", "pandas", "numpy", "sql"],
        "search_query": "Machine Learning Engineer",
    },
    {
        "title": "Data Engineer",
        "keywords": ["python", "sql", "spark", "airflow", "dbt", "snowflake", "postgresql", "aws", "docker", "data engineering"],
        "search_query": "Data Engineer",
    },
    {
        "title": "Data Analyst",
        "keywords": ["sql", "python", "pandas", "excel", "power bi", "tableau", "data analysis"],
        "search_query": "Data Analyst",
    },
    {
        "title": "DevOps / Cloud Engineer",
        "keywords": ["docker", "kubernetes", "aws", "gcp", "azure", "terraform", "ci/cd", "github actions", "linux", "devops"],
        "search_query": "DevOps Cloud Engineer",
    },
    {
        "title": "QA / Automation Engineer",
        "keywords": ["playwright", "selenium", "pytest", "cypress", "jest", "python", "javascript", "ci/cd"],
        "search_query": "QA Automation Engineer",
    },
    {
        "title": "Software Engineer",
        "keywords": ["python", "javascript", "java", "go", "git", "sql", "docker", "rest api"],
        "search_query": "Software Engineer",
    },
]


def extract_text_from_file(filename: str, content: bytes) -> str:
    """Extract plain text from PDF, DOCX, or plain-text resume uploads."""
    lower = filename.lower()
    if lower.endswith(".pdf"):
        reader = PdfReader(io.BytesIO(content))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n".join(pages).strip()

    if lower.endswith(".docx"):
        doc = Document(io.BytesIO(content))
        parts: list[str] = []
        for para in doc.paragraphs:
            if para.text.strip():
                parts.append(para.text.strip())
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    parts.append(row_text)
        return "\n".join(parts).strip()

    # Fallback: UTF-8 / Latin-1 plain text or markdown
    try:
        return content.decode("utf-8").strip()
    except UnicodeDecodeError:
        return content.decode("latin-1", errors="replace").strip()


def _extract_skills_deterministic(text: str) -> list[str]:
    lower = text.lower()
    found: list[str] = []
    for skill in SKILL_CATALOG:
        # Word-boundary-aware match allowing punctuation like c++, node.js, next.js
        pattern = r"(?<![a-z0-9])" + re.escape(skill) + r"(?![a-z0-9])"
        if re.search(pattern, lower):
            found.append(skill)
    return found


def _estimate_years_experience(text: str) -> float:
    explicit = re.findall(r"(\d+(?:\.\d+)?)\+?\s*(?:years?|yrs?)\s+(?:of\s+)?experience", text, re.IGNORECASE)
    if explicit:
        return max(float(x) for x in explicit)

    years = [int(y) for y in re.findall(r"\b(20\d{2}|19\d{2})\b", text) if 1995 <= int(y) <= 2026]
    if len(years) >= 2:
        span = max(years) - min(years)
        if 0 < span <= 25:
            return float(span)
    return 1.0


def _heuristic_analyze_resume(resume_text: str) -> dict[str, Any]:
    lines = [line.strip() for line in resume_text.splitlines() if line.strip()]
    name = lines[0][:80] if lines else "Candidate"
    email_match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", resume_text)
    phone_match = re.search(r"(\+?\d[\d\s\-().]{7,}\d)", resume_text)

    skills = _extract_skills_deterministic(resume_text)
    years_exp = _estimate_years_experience(resume_text)
    lower = resume_text.lower()

    role_scores: list[dict[str, Any]] = []
    for profile in ROLE_PROFILES:
        kws = profile["keywords"]
        matched = [kw for kw in kws if kw in skills or kw in lower]
        if not matched:
            continue
        ratio = len(matched) / len(kws)
        confidence = min(96, max(45, int(40 + ratio * 60)))
        role_scores.append(
            {
                "title": profile["title"],
                "confidence": confidence,
                "reason": f"Matches {len(matched)}/{len(kws)} core skills: {', '.join(matched[:6])}",
                "search_query": profile["search_query"],
            }
        )

    role_scores.sort(key=lambda r: r["confidence"], reverse=True)
    if not role_scores:
        role_scores = [
            {
                "title": "Software Engineer",
                "confidence": 65,
                "reason": "General technical background extracted from resume.",
                "search_query": "Software Engineer",
            }
        ]

    # Extract bullet lines as experience/project evidence
    bullets = [
        line.lstrip("•-*▪ ").strip()
        for line in lines
        if line.startswith(("•", "-", "*", "▪")) and len(line) > 20
    ][:12]

    return {
        "candidate_name": name,
        "email": email_match.group(0) if email_match else "",
        "phone": phone_match.group(0).strip() if phone_match else "",
        "location": "",
        "years_experience": years_exp,
        "seniority": "Senior" if years_exp >= 5 else ("Mid-Level" if years_exp >= 2 else "Junior / Entry"),
        "summary": " ".join(lines[1:4])[:400] if len(lines) > 1 else resume_text[:300],
        "skills": skills,
        "experience_bullets": bullets,
        "recommended_roles": role_scores[:5],
        "analysis_mode": "heuristic",
    }


def analyze_resume(resume_text: str) -> dict[str, Any]:
    """Analyze resume text with LLM (when configured) or deterministic fallback."""
    cleaned = resume_text.strip()
    if len(cleaned) < 40:
        raise ValueError("Resume text is too short to analyze. Please upload a complete resume.")

    system_prompt = (
        "You are an expert technical recruiter and career advisor. "
        "Analyze the resume accurately without inventing skills or experience. "
        "Return strict JSON matching this schema:\n"
        "{\n"
        '  "candidate_name": string,\n'
        '  "email": string,\n'
        '  "phone": string,\n'
        '  "location": string,\n'
        '  "years_experience": number,\n'
        '  "seniority": "Intern"|"Junior / Entry"|"Mid-Level"|"Senior"|"Lead / Staff",\n'
        '  "summary": string,\n'
        '  "skills": [string],\n'
        '  "experience_bullets": [string],\n'
        '  "recommended_roles": [\n'
        "    {\n"
        '      "title": string,\n'
        '      "confidence": integer (0-100),\n'
        '      "reason": string,\n'
        '      "search_query": string (short job search query like "Python Backend Developer")\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "Provide 3 to 5 realistic recommended_roles ordered by confidence descending."
    )
    user_prompt = f"Analyze this resume and determine which roles the candidate fits best:\n\n{cleaned[:12000]}"

    try:
        llm_result = call_llm_json(system_prompt, user_prompt)
    except Exception:
        llm_result = None

    if isinstance(llm_result, dict) and llm_result.get("recommended_roles"):
        # Merge deterministic skill extraction so no obvious skill tags are missed
        det_skills = _extract_skills_deterministic(cleaned)
        existing_lower = {s.lower() for s in llm_result.get("skills", [])}
        merged_skills = list(llm_result.get("skills", []))
        for s in det_skills:
            if s.lower() not in existing_lower:
                merged_skills.append(s)
        llm_result["skills"] = merged_skills
        llm_result["analysis_mode"] = "llm"
        return llm_result

    return _heuristic_analyze_resume(cleaned)
