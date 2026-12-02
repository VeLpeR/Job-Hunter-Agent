# Job Hunter Agent

Local AI-assisted job discovery, suitability scoring, and resume tailoring dashboard built with FastAPI.

## Features
- **Resume Analyzer & Role-Fit Discovery**: Upload PDF, DOCX, TXT/MD, or paste resume text to extract skills and best-fit roles.
- **Fresh Online Job Finder (Last 3 / 5 / 7 Days)**: Fetches real postings from **Naukri**, **Indeed**, **Remotive**, **RemoteOK**, **Arbeitnow**, **Jobicy**, **Himalayas**, plus **India Tech ATS Boards** (Greenhouse, Lever, Ashby, SmartRecruiters) and optional **JSearch** / **Adzuna** aggregators.
- **Geo & Remote-Scope Filtering**: Distinguishes **India**, **APAC**, and **Worldwide Remote** roles from region-locked (US/EU/UK-only) remote postings.
- **0–100 Suitability Scoring (60+ Floor)**:
  - `95–100`: Apply As-Is
  - `75–94`: Needs Resume Update (highlights missing keywords & tailoring button)
  - `60–74`: Moderate Fit
- **Resume Update Studio & Exporter**: Generates grounded resume updates and exports to `.pdf` or `.docx`.
- **Applied Job Tracking**: Tracks clicked/applied jobs in SQLite (`data/job_hunter.db`) to prevent repeat clicks.

## Quick Start (Windows)
1. Copy `.env.example` to `.env` and optionally add your `GEMINI_API_KEY` (works without keys in free heuristic mode).
2. Double-click `start_job_hunter.bat` or run:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\activate
   pip install -r requirements.txt
   python -m uvicorn app.main:app --host 127.0.0.1 --port 8085 --reload
   ```
3. Open `http://127.0.0.1:8085`.

## Tests
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
