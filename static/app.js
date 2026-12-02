const state = {
  resumeId: null,
  profile: null,
  jobs: [],
  activeFilter: "all",
  activeTailorJobId: null,
};

const SAMPLE_RESUME = `Aarav Sharma
aarav.sharma@example.com | +91-9876543210 | Bengaluru, India

SUMMARY
Backend & AI Software Engineer with 3+ years of experience building Python APIs, LLM automation pipelines, and cloud-deployed web applications.

SKILLS
Python, FastAPI, Django, PostgreSQL, Redis, Docker, REST API, Git, Linux, Whisper, FFmpeg, OpenCV, OpenAI, Gemini, HuggingFace, CI/CD, GitHub Actions, Pytest

EXPERIENCE
Software Engineer | MediaFlow AI | 2023 - Present
- Built automated video processing and social media publishing pipelines using Python, FastAPI, FFmpeg, and Whisper.
- Designed REST APIs backed by PostgreSQL and Redis handling 50k+ daily async jobs.
- Containerized microservices with Docker and automated testing using Pytest and GitHub Actions.

Junior Python Developer | CloudBridge Tech | 2021 - 2023
- Developed backend services with Django and SQL for internal analytics dashboards.
- Integrated third-party OAuth2 and webhook workflows for enterprise clients.

EDUCATION
B.Tech in Computer Science, 2021`;

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function updateSettingsUI(settings) {
  const badge = $("llmBadge");
  if (!settings) return;
  if (settings.llm_provider === "gemini") {
    badge.textContent = `AI: Gemini (${settings.gemini_model})`;
    badge.className = "pill pill-green";
  } else if (settings.llm_provider === "openai") {
    badge.textContent = `AI: ${settings.openai_model}`;
    badge.className = "pill pill-green";
  } else {
    badge.textContent = "Mode: Free Heuristic";
    badge.className = "pill pill-muted";
  }
  $("cfgGeminiModel").value = settings.gemini_model || "gemini-2.5-flash";
  $("cfgOpenAiUrl").value = settings.openai_base_url || "https://api.openai.com/v1";
  $("cfgOpenAiModel").value = settings.openai_model || "gpt-4o-mini";
  $("cfgAdzunaCountry").value = settings.adzuna_country || "in";
}

function renderProfile(resumeData) {
  state.resumeId = resumeData.resume_id || resumeData.id;
  state.profile = resumeData.profile;
  const p = state.profile;

  $("profilePanel").classList.remove("hidden");
  $("candidateName").textContent = p.candidate_name || "Candidate";
  $("candidateSummary").textContent = p.summary || "";
  $("seniorityBadge").textContent = p.seniority || "Candidate";
  $("yearsBadge").textContent = `${p.years_experience ?? 1} yrs exp • ${p.analysis_mode === "llm" ? "AI Analyzed" : "Smart Parsed"}`;

  // Render recommended roles as selectable search chips
  const rolesEl = $("recommendedRoles");
  rolesEl.innerHTML = "";
  const selectedQueries = new Set();
  (p.recommended_roles || []).forEach((role, idx) => {
    const selected = idx < 2;
    if (selected && role.search_query) selectedQueries.add(role.search_query);

    const div = document.createElement("div");
    div.className = `role-chip ${selected ? "selected" : ""}`;
    div.innerHTML = `
      <div>
        <strong>${escapeHtml(role.title)}</strong>
        <small>${escapeHtml(role.reason || "")}</small>
      </div>
      <span class="pill pill-blue">${role.confidence}% fit</span>
    `;
    div.addEventListener("click", () => {
      div.classList.toggle("selected");
      syncQueriesFromRoleChips();
    });
    div.dataset.query = role.search_query || role.title;
    rolesEl.appendChild(div);
  });

  if (!$("searchQueries").value.trim() && selectedQueries.size > 0) {
    $("searchQueries").value = Array.from(selectedQueries).join(", ");
  }

  const skillsEl = $("extractedSkills");
  skillsEl.innerHTML = (p.skills || [])
    .map((s) => `<span class="tag">${escapeHtml(s)}</span>`)
    .join("");
}

function syncQueriesFromRoleChips() {
  const active = Array.from(document.querySelectorAll(".role-chip.selected"))
    .map((el) => el.dataset.query)
    .filter(Boolean);
  $("searchQueries").value = active.join(", ");
}

function renderSourceReports(reports) {
  const el = $("sourceReports");
  if (!reports || !reports.length) {
    el.classList.add("hidden");
    return;
  }
  el.classList.remove("hidden");
  el.innerHTML = reports
    .map((r) => {
      const cls = r.status === "ok" ? "pill-green" : "pill-rose";
      const label = r.status === "ok" ? `${r.source}: ${r.fetched} scanned` : `${r.source}: unavailable`;
      return `<span class="pill ${cls}">${escapeHtml(label)}</span>`;
    })
    .join("");
}

function updateStats(jobs) {
  $("statTotal").textContent = jobs.length;
  $("statApply").textContent = jobs.filter((j) => j.score >= 95).length;
  $("statUpdate").textContent = jobs.filter((j) => j.score >= 75 && j.score < 95).length;
  $("statModerate").textContent = jobs.filter((j) => j.score >= 60 && j.score < 75).length;
  $("statApplied").textContent = jobs.filter((j) => j.applied).length;
}

async function setJobApplied(jobId, applied) {
  const job = state.jobs.find((j) => j.job_id === jobId);
  if (!job) return;
  try {
    if (applied) {
      const resp = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/applied`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          apply_url: job.apply_url || "",
          title: job.title || "",
          company: job.company || "",
        }),
      });
      const data = await resp.json();
      job.applied = true;
      job.applied_at = data.applied_at;
    } else {
      await fetch(`/api/jobs/${encodeURIComponent(jobId)}/applied`, { method: "DELETE" });
      job.applied = false;
      job.applied_at = null;
    }
    updateStats(state.jobs);
    renderJobs();
  } catch (err) {
    console.error("Failed to update applied state:", err);
  }
}

function renderJobs() {
  const listEl = $("jobsList");
  const textQ = $("textFilter").value.trim().toLowerCase();
  const hideApplied = $("hideApplied").checked;

  let filtered = state.jobs.filter((job) => {
    if (job.score < 60) return false;
    if (hideApplied && job.applied) return false;
    if (state.activeFilter === "recommended" && job.score < 75) return false;
    if (state.activeFilter === "apply_as_is" && job.score < 95) return false;
    if (state.activeFilter === "update_resume" && (job.score < 75 || job.score >= 95)) return false;
    if (state.activeFilter === "applied" && !job.applied) return false;
    if (textQ) {
      const hay = `${job.title} ${job.company} ${job.location} ${job.source} ${(job.matched_skills || []).join(" ")}`.toLowerCase();
      if (!hay.includes(textQ)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    listEl.innerHTML = `<div class="empty-state">No jobs match the current filter (60+ score floor active). Try widening "Posted Within" to 7 days or adjusting your role queries.</div>`;
    return;
  }

  listEl.innerHTML = filtered
    .map((job) => {
      const scoreClass = job.score >= 95 ? "score-high" : job.score >= 75 ? "score-mid" : "score-low";
      const verdictBadge =
        job.score >= 95
          ? `<span class="pill pill-green">95+ Apply As-Is</span>`
          : job.score >= 75
          ? `<span class="pill pill-amber">Needs Resume Update</span>`
          : `<span class="pill pill-muted">60–74 Moderate Fit</span>`;

      const geoBadge = job.geo_label
        ? `<span class="pill ${job.geo_scope === "india" || job.geo_scope === "worldwide" ? "pill-blue" : "pill-amber"}">${escapeHtml(job.geo_label)}</span>`
        : "";

      const appliedBadge = job.applied
        ? `<span class="pill pill-green">✓ Applied</span>`
        : "";

      const updateBtnClass = job.score < 95 ? "btn btn-amber" : "btn btn-secondary";
      const updateBtnText = job.score < 95 ? "✏ Update Resume" : "✨ Fine-Tune Resume";

      const applyLinkBtn = job.applied
        ? `<a class="btn btn-applied" href="${escapeHtml(job.apply_url)}" target="_blank" rel="noopener noreferrer" data-apply-job="${escapeHtml(job.job_id)}">✓ Applied — Open Again ↗</a>
           <button class="btn btn-undo" data-unapply-job="${escapeHtml(job.job_id)}">Undo Applied</button>`
        : `<a class="btn btn-primary" href="${escapeHtml(job.apply_url)}" target="_blank" rel="noopener noreferrer" data-apply-job="${escapeHtml(job.job_id)}">Apply Link ↗</a>`;

      const matchedTags = (job.matched_skills || [])
        .slice(0, 6)
        .map((s) => `<span class="tag tag-match">✓ ${escapeHtml(s)}</span>`)
        .join("");
      const missingTags = (job.missing_skills || [])
        .slice(0, 5)
        .map((s) => `<span class="tag tag-miss">+ ${escapeHtml(s)}</span>`)
        .join("");

      return `
        <article class="job-card ${job.applied ? "is-applied" : ""}">
          <div class="score-ring ${scoreClass}">
            <span>${job.score}</span>
            <small>/ 100</small>
          </div>
          <div>
            <div class="job-head">
              <h3 class="job-title">${escapeHtml(job.title)}</h3>
              ${appliedBadge}
              ${verdictBadge}
              ${geoBadge}
              <span class="pill pill-muted">${escapeHtml(job.source)}</span>
            </div>
            <p class="job-meta">
              <strong>${escapeHtml(job.company)}</strong> &bull; ${escapeHtml(job.location)}
              ${job.remote ? " &bull; Remote" : ""}
              &bull; Posted ${escapeHtml(job.posted_age_label)}
              ${job.salary ? ` &bull; ${escapeHtml(job.salary)}` : ""}
            </p>
            <p class="job-reason">${escapeHtml(job.score_reason || "")}</p>
            <div class="job-skills-row">${matchedTags}${missingTags}</div>
          </div>
          <div class="job-actions">
            ${applyLinkBtn}
            <button class="${updateBtnClass}" data-tailor-job="${escapeHtml(job.job_id)}">
              ${updateBtnText}
            </button>
          </div>
        </article>
      `;
    })
    .join("");

  listEl.querySelectorAll("[data-apply-job]").forEach((link) => {
    link.addEventListener("click", () => setJobApplied(link.dataset.applyJob, true));
  });
  listEl.querySelectorAll("[data-unapply-job]").forEach((btn) => {
    btn.addEventListener("click", () => setJobApplied(btn.dataset.unapplyJob, false));
  });
  listEl.querySelectorAll("[data-tailor-job]").forEach((btn) => {
    btn.addEventListener("click", () => openTailorModal(btn.dataset.tailorJob, false));
  });
}

async function openTailorModal(jobId, force = false) {
  state.activeTailorJobId = jobId;
  const job = state.jobs.find((j) => j.job_id === jobId);
  $("tailorModal").classList.remove("hidden");
  $("tailorModalTitle").textContent = job ? `Update Resume: ${job.title}` : "Tailor Resume";
  $("tailorModalSub").textContent = job ? `${job.company} • Current Score: ${job.score}/100` : "";
  $("tailorLoading").classList.remove("hidden");
  $("tailorContent").classList.add("hidden");

  try {
    const resp = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/tailor`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ resume_id: state.resumeId, force }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Failed to generate tailored resume");

    const t = data.tailored;
    $("tailorCurrentScore").textContent = `${t.current_score}/100`;
    $("tailorNewScore").textContent = `${t.estimated_new_score}/100`;
    $("tailorChangesList").innerHTML = (t.changes_made || [])
      .map((c) => `<li>${escapeHtml(c)}</li>`)
      .join("");
    $("tailorKeywordsList").innerHTML = (t.keywords_to_verify || []).length
      ? t.keywords_to_verify.map((k) => `<span class="tag tag-miss">${escapeHtml(k)}</span>`).join("")
      : `<span class="muted-text">No missing keywords detected!</span>`;
    $("tailorMarkdown").value = t.tailored_resume_markdown || "";

    $("tailorLoading").classList.add("hidden");
    $("tailorContent").classList.remove("hidden");
  } catch (err) {
    $("tailorLoading").classList.add("hidden");
    alert(err.message);
    $("tailorModal").classList.add("hidden");
  }
}

async function exportTailored(format) {
  const markdown_text = $("tailorMarkdown").value;
  if (!markdown_text.trim()) return;
  const job = state.jobs.find((j) => j.job_id === state.activeTailorJobId);
  const filename = job ? `resume_${job.company}_${job.title}` : "tailored_resume";

  const resp = await fetch("/api/tailor/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ markdown_text, format, filename }),
  });
  if (!resp.ok) {
    alert("Export failed.");
    return;
  }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${filename.replace(/[^a-z0-9_-]+/gi, "_")}.${format}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

async function analyzeResume() {
  const fileInput = $("resumeFile");
  const textVal = $("resumeText").value.trim();
  const formData = new FormData();

  if (fileInput.files && fileInput.files[0]) {
    formData.append("file", fileInput.files[0]);
  } else if (textVal) {
    formData.append("resume_text", textVal);
  } else {
    $("analyzeStatus").textContent = "Please upload a file or paste resume text first.";
    return;
  }

  $("analyzeBtn").disabled = true;
  $("analyzeStatus").textContent = "Reading resume and finding best-fit roles...";

  try {
    const resp = await fetch("/api/resume/analyze", { method: "POST", body: formData });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Resume analysis failed");

    $("resumeText").value = data.raw_text || textVal;
    renderProfile(data);
    $("analyzeStatus").textContent = "Resume analyzed! Pick your roles below and run Step 2.";
  } catch (err) {
    $("analyzeStatus").textContent = `Error: ${err.message}`;
  } finally {
    $("analyzeBtn").disabled = false;
  }
}

async function searchJobs() {
  if (!state.resumeId) {
    $("searchStatus").textContent = "Please analyze your resume in Step 1 first.";
    return;
  }
  const queries = $("searchQueries")
    .value.split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const customBoards = $("customBoards")
    .value.split(",")
    .map((s) => s.trim())
    .filter(Boolean);

  $("searchJobsBtn").disabled = true;
  $("searchStatus").textContent = "Fetching jobs from the last few days and scoring against your resume...";

  try {
    const resp = await fetch("/api/jobs/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        resume_id: state.resumeId,
        queries,
        max_age_days: parseInt($("maxAgeDays").value, 10),
        location: $("locationInput").value.trim(),
        remote_only: $("remoteOnly").checked,
        exclude_restricted_remote: $("excludeRestrictedRemote").checked,
        include_india_boards: $("includeIndiaBoards").checked,
        min_score: 60,
        custom_boards: customBoards,
      }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Job search failed");

    state.jobs = data.jobs || [];
    renderSourceReports(data.source_reports || []);
    updateStats(state.jobs);
    renderJobs();
    const hiddenLow = data.counts?.filtered_below_min || 0;
    $("searchStatus").textContent = `Found ${state.jobs.length} jobs (60+ score, last ${data.max_age_days} days${hiddenLow ? `; ${hiddenLow} below 60 hidden` : ""}).`;
  } catch (err) {
    $("searchStatus").textContent = `Error: ${err.message}`;
  } finally {
    $("searchJobsBtn").disabled = false;
  }
}

async function loadInitialState() {
  try {
    const resp = await fetch("/api/state");
    const data = await resp.json();
    updateSettingsUI(data.settings);
    if (data.resume) {
      $("resumeText").value = data.resume.raw_text || "";
      renderProfile(data.resume);
    }
    if (data.latest_run) {
      state.jobs = data.latest_run.jobs || [];
      if (data.latest_run.queries?.length) {
        $("searchQueries").value = data.latest_run.queries.join(", ");
      }
      renderSourceReports(data.latest_run.source_reports || []);
      updateStats(state.jobs);
      renderJobs();
    }
  } catch (err) {
    console.error("Failed loading initial state:", err);
  }
}

function wireEvents() {
  $("browseBtn").addEventListener("click", () => $("resumeFile").click());
  $("resumeFile").addEventListener("change", (e) => {
    const f = e.target.files[0];
    if (f) {
      $("selectedFileName").textContent = f.name;
      $("selectedFileName").classList.remove("hidden");
    }
  });

  const dz = $("dropZone");
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    if (e.dataTransfer.files.length) {
      $("resumeFile").files = e.dataTransfer.files;
      $("selectedFileName").textContent = e.dataTransfer.files[0].name;
      $("selectedFileName").classList.remove("hidden");
    }
  });

  $("loadSampleBtn").addEventListener("click", () => {
    $("resumeFile").value = "";
    $("selectedFileName").classList.add("hidden");
    $("resumeText").value = SAMPLE_RESUME;
    $("analyzeStatus").textContent = "Sample resume loaded. Click 'Analyze Resume & Find My Roles'.";
  });

  $("analyzeBtn").addEventListener("click", analyzeResume);
  $("searchJobsBtn").addEventListener("click", searchJobs);
  $("textFilter").addEventListener("input", renderJobs);
  $("hideApplied").addEventListener("change", renderJobs);

  $("filterTabs").querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("filterTabs").querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.activeFilter = btn.dataset.filter;
      renderJobs();
    });
  });

  // Tailor modal
  const closeTailor = () => $("tailorModal").classList.add("hidden");
  $("closeTailorBtn").addEventListener("click", closeTailor);
  $("closeTailorBackdrop").addEventListener("click", closeTailor);
  $("regenTailorBtn").addEventListener("click", () => {
    if (state.activeTailorJobId) openTailorModal(state.activeTailorJobId, true);
  });
  $("copyTailoredBtn").addEventListener("click", async () => {
    await navigator.clipboard.writeText($("tailorMarkdown").value);
    $("copyTailoredBtn").textContent = "✓ Copied!";
    setTimeout(() => ($("copyTailoredBtn").textContent = "Copy Text"), 1500);
  });
  $("downloadPdfBtn").addEventListener("click", () => exportTailored("pdf"));
  $("downloadDocxBtn").addEventListener("click", () => exportTailored("docx"));

  // Settings modal
  const closeSettings = () => $("settingsModal").classList.add("hidden");
  $("openSettingsBtn").addEventListener("click", () => $("settingsModal").classList.remove("hidden"));
  $("closeSettingsBtn").addEventListener("click", closeSettings);
  $("closeSettingsBackdrop").addEventListener("click", closeSettings);
  $("saveSettingsBtn").addEventListener("click", async () => {
    const payload = {
      GEMINI_MODEL: $("cfgGeminiModel").value,
      OPENAI_BASE_URL: $("cfgOpenAiUrl").value,
      OPENAI_MODEL: $("cfgOpenAiModel").value,
      ADZUNA_COUNTRY: $("cfgAdzunaCountry").value,
    };
    if ($("cfgGeminiKey").value.trim()) payload.GEMINI_API_KEY = $("cfgGeminiKey").value.trim();
    if ($("cfgOpenAiKey").value.trim()) payload.OPENAI_API_KEY = $("cfgOpenAiKey").value.trim();
    if ($("cfgRapidApiKey").value.trim()) payload.RAPIDAPI_KEY = $("cfgRapidApiKey").value.trim();
    if ($("cfgAdzunaId").value.trim()) payload.ADZUNA_APP_ID = $("cfgAdzunaId").value.trim();
    if ($("cfgAdzunaKey").value.trim()) payload.ADZUNA_APP_KEY = $("cfgAdzunaKey").value.trim();

    const resp = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await resp.json();
    updateSettingsUI(data.settings);
    $("settingsStatus").textContent = "Saved!";
    setTimeout(() => {
      $("settingsStatus").textContent = "";
      closeSettings();
    }, 800);
  });
}

wireEvents();
loadInitialState();
