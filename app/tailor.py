"""Resume tailoring engine (grounded edits) and DOCX/PDF exporter."""

from __future__ import annotations

import io
import re
from typing import Any

from docx import Document
from docx.shared import Inches, Pt, RGBColor
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from app.llm_client import call_llm_json


def _heuristic_tailor_resume(
    resume_text: str,
    profile: dict[str, Any],
    job: dict[str, Any],
) -> dict[str, Any]:
    name = profile.get("candidate_name") or "Candidate"
    contact_bits = [x for x in (profile.get("email"), profile.get("phone"), profile.get("location")) if x]
    contact_line = " | ".join(contact_bits)

    matched = job.get("matched_skills") or []
    missing = job.get("missing_skills") or []
    base_skills = profile.get("skills") or []
    # Put matched JD skills at the top of the skills list
    ordered_skills = list(dict.fromkeys(matched + [s for s in base_skills if s.lower() not in {m.lower() for m in matched}]))

    target_title = job.get("title", "Target Role")
    company = job.get("company", "Company")
    years = profile.get("years_experience", 1)

    tailored_summary = (
        f"Results-driven professional with {years}+ years of experience aligned with {target_title} at {company}. "
        f"Hands-on expertise in {', '.join(ordered_skills[:8]) or 'software engineering and problem solving'}. "
        f"Proven track record building reliable systems and delivering measurable impact."
    )

    bullets = profile.get("experience_bullets") or []
    if not bullets:
        bullets = [
            line.strip()
            for line in resume_text.splitlines()
            if len(line.strip()) > 30
        ][:6]

    changes_made = [
        f"Aligned Professional Summary directly to '{target_title}' at {company}.",
        f"Prioritized {len(matched)} matched skills ({', '.join(matched[:6]) or 'core skills'}) at the top of Technical Skills.",
    ]
    if missing:
        changes_made.append(
            f"Highlighted missing JD keywords to review and add ONLY if you have real experience with them: {', '.join(missing[:6])}."
        )

    md_lines = [f"# {name}"]
    if contact_line:
        md_lines.append(contact_line)
    md_lines.extend(
        [
            "",
            "## Professional Summary",
            tailored_summary,
            "",
            "## Core Skills (Prioritized for Role)",
            ", ".join(ordered_skills[:18]) if ordered_skills else "N/A",
            "",
            "## Key Experience & Highlights",
        ]
    )
    for b in bullets[:10]:
        md_lines.append(f"- {b}")

    if missing:
        md_lines.extend(
            [
                "",
                "## Keywords to Verify Before Submitting (Add Only If Accurate)",
                ", ".join(missing[:8]),
            ]
        )

    current_score = int(job.get("score", 75))
    est_score = min(98, current_score + max(6, min(16, (98 - current_score) // 2 + 5)))

    return {
        "job_id": job.get("job_id"),
        "current_score": current_score,
        "estimated_new_score": est_score,
        "changes_made": changes_made,
        "keywords_to_verify": missing[:10],
        "tailored_summary": tailored_summary,
        "tailored_resume_markdown": "\n".join(md_lines),
        "tailor_mode": "heuristic",
    }


def tailor_resume_for_job(
    resume_text: str,
    profile: dict[str, Any],
    job: dict[str, Any],
) -> dict[str, Any]:
    """Generate a tailored resume draft and concrete update suggestions for a specific job."""
    system_prompt = (
        "You are an ethical, expert ATS resume editor. "
        "Tailor the candidate's resume to better match the target job description WITHOUT inventing fake employers, "
        "degrees, certifications, or skills they don't have. Focus on rewording existing accomplishments to mirror JD "
        "terminology, updating the summary, and reordering skills.\n"
        "Return strict JSON matching:\n"
        "{\n"
        '  "estimated_new_score": integer (0-100),\n'
        '  "changes_made": [string],\n'
        '  "keywords_to_verify": [string] (JD skills missing from resume that user should add only if true),\n'
        '  "tailored_summary": string,\n'
        '  "tailored_resume_markdown": string (complete, clean Markdown resume using #, ##, and - bullets)\n'
        "}"
    )

    user_prompt = (
        f"Target Job: {job.get('title')} at {job.get('company')}\n"
        f"Current Match Score: {job.get('score')}/100\n"
        f"Matched Skills: {job.get('matched_skills', [])}\n"
        f"Missing Skills: {job.get('missing_skills', [])}\n\n"
        f"Job Description:\n{job.get('description', '')[:3500]}\n\n"
        f"Original Resume:\n{resume_text[:8000]}"
    )

    try:
        llm_out = call_llm_json(system_prompt, user_prompt, timeout=60)
    except Exception:
        llm_out = None

    if isinstance(llm_out, dict) and llm_out.get("tailored_resume_markdown"):
        current_score = int(job.get("score", 75))
        est = max(current_score, min(99, int(llm_out.get("estimated_new_score", current_score + 10))))
        return {
            "job_id": job.get("job_id"),
            "current_score": current_score,
            "estimated_new_score": est,
            "changes_made": llm_out.get("changes_made", []),
            "keywords_to_verify": llm_out.get("keywords_to_verify", job.get("missing_skills", [])),
            "tailored_summary": llm_out.get("tailored_summary", ""),
            "tailored_resume_markdown": llm_out["tailored_resume_markdown"],
            "tailor_mode": "llm",
        }

    return _heuristic_tailor_resume(resume_text, profile, job)


def markdown_to_docx_bytes(markdown_text: str) -> bytes:
    """Render a Markdown resume into a clean formatted DOCX byte stream."""
    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(0.6)
        section.bottom_margin = Inches(0.6)
        section.left_margin = Inches(0.7)
        section.right_margin = Inches(0.7)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(10.5)

    for raw_line in markdown_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# "):
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(2)
            run = p.add_run(line[2:].strip())
            run.bold = True
            run.font.size = Pt(18)
            run.font.color.rgb = RGBColor(20, 35, 70)
        elif line.startswith("## "):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(8)
            p.paragraph_format.space_after = Pt(2)
            run = p.add_run(line[3:].strip().upper())
            run.bold = True
            run.font.size = Pt(11.5)
            run.font.color.rgb = RGBColor(37, 99, 235)
        elif line.startswith("### "):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(5)
            p.paragraph_format.space_after = Pt(1)
            run = p.add_run(line[4:].strip())
            run.bold = True
            run.font.size = Pt(11)
        elif line.startswith(("- ", "* ")):
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.space_after = Pt(2)
            p.add_run(re.sub(r"\*\*(.*?)\*\*", r"\1", line[2:].strip()))
        else:
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(3)
            p.add_run(re.sub(r"\*\*(.*?)\*\*", r"\1", line))

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _escape_xml(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def markdown_to_pdf_bytes(markdown_text: str) -> bytes:
    """Render a Markdown resume into a clean ATS-friendly PDF byte stream."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=LETTER,
        leftMargin=0.65 * inch,
        rightMargin=0.65 * inch,
        topMargin=0.55 * inch,
        bottomMargin=0.55 * inch,
    )
    styles = getSampleStyleSheet()
    name_style = ParagraphStyle(
        "ResumeName",
        parent=styles["Heading1"],
        fontSize=18,
        leading=22,
        spaceAfter=4,
    )
    h2_style = ParagraphStyle(
        "ResumeH2",
        parent=styles["Heading2"],
        fontSize=11.5,
        leading=14,
        spaceBefore=8,
        spaceAfter=3,
        textColor="#1d4ed8",
    )
    body_style = ParagraphStyle(
        "ResumeBody",
        parent=styles["Normal"],
        fontSize=10,
        leading=13.5,
        spaceAfter=3,
    )
    bullet_style = ParagraphStyle(
        "ResumeBullet",
        parent=body_style,
        leftIndent=14,
        firstLineIndent=-8,
        spaceAfter=2.5,
    )

    story: list[Any] = []
    for raw_line in markdown_text.splitlines():
        line = raw_line.strip()
        if not line:
            story.append(Spacer(1, 3))
            continue
        clean = _escape_xml(re.sub(r"\*\*(.*?)\*\*", r"\1", line))
        if line.startswith("# "):
            story.append(Paragraph(_escape_xml(line[2:].strip()), name_style))
        elif line.startswith("## "):
            story.append(Paragraph(_escape_xml(line[3:].strip().upper()), h2_style))
        elif line.startswith("### "):
            story.append(Paragraph(f"<b>{_escape_xml(line[4:].strip())}</b>", body_style))
        elif line.startswith(("- ", "* ")):
            bullet_text = _escape_xml(re.sub(r"\*\*(.*?)\*\*", r"\1", line[2:].strip()))
            story.append(Paragraph(f"&bull; {bullet_text}", bullet_style))
        else:
            story.append(Paragraph(clean, body_style))

    doc.build(story)
    return buf.getvalue()
