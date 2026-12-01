"use client";

import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";

const API = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000/api/v1";
const CAPTCHA_LENGTH = 6;

type JobStatus = "queued" | "running" | "waiting_for_captcha" | "completed" | "failed";
type JobFilter = "all" | "queued" | "running" | "completed" | "failed";
type Section = "overview" | "jobs" | "cases";

type Job = {
  id: string;
  cnr: string;
  status: JobStatus;
  error: string | null;
  error_category: string | null;
  technical_error: string | null;
  progress: number;
  case_id: string | null;
  captcha_token: string | null;
  queue_position: number | null;
  waiting_seconds: number;
  estimated_wait_seconds: number | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
};

type CaseRecord = {
  id: string;
  cnr: string;
  title: string;
  status: string;
  court: string;
  details: Record<string, string>;
  last_fetched_at: string;
  events: { event_date: string; description: string }[];
  documents: { id: string; title: string; downloaded_at: string }[];
};

type DashboardData = { jobs: Job[]; cases: CaseRecord[] };

const jobFilters: { id: JobFilter; label: string }[] = [
  { id: "all", label: "All Jobs" },
  { id: "queued", label: "Queued Jobs" },
  { id: "running", label: "Running Jobs" },
  { id: "completed", label: "Completed Jobs" },
  { id: "failed", label: "Failed Jobs" },
];

const statusStyles: Record<JobStatus, string> = {
  queued: "status-queued",
  running: "status-running",
  waiting_for_captcha: "status-captcha",
  completed: "status-completed",
  failed: "status-failed",
};

const failureLabels: Record<string, string> = {
  captcha_timeout: "CAPTCHA entry timed out",
  captcha_rejected: "CAPTCHA rejected",
  captcha_image_error: "CAPTCHA image unavailable",
  captcha_refresh_error: "CAPTCHA refresh issue",
  invalid_cnr: "CNR not found",
  network_error: "Network issue",
  portal_timeout: "Portal timed out",
  browser_error: "Browser issue",
  database_error: "Database issue",
  storage_error: "Storage issue",
  interrupted: "Search interrupted",
  portal_response: "No case details returned",
  search_error: "Search error",
};

function formatDuration(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  const remaining = seconds % 60;
  return minutes ? `${minutes}m ${remaining}s` : `${remaining}s`;
}

function formatDate(value: string): string {
  return new Date(value).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

async function responseError(response: Response, fallback: string): Promise<Error> {
  try {
    const body = await response.json();
    return new Error(body.detail ?? fallback);
  } catch {
    return new Error(fallback);
  }
}

export default function Home() {
  const [cnr, setCnr] = useState("");
  const [jobs, setJobs] = useState<Job[]>([]);
  const [cases, setCases] = useState<CaseRecord[]>([]);
  const [selectedCase, setSelectedCase] = useState<CaseRecord | null>(null);
  const [captchaAnswers, setCaptchaAnswers] = useState<Record<string, string>>({});
  const [refreshingCaptchas, setRefreshingCaptchas] = useState<Record<string, boolean>>({});
  const [submittedCaptchaTokens, setSubmittedCaptchaTokens] = useState<Record<string, string>>({});
  const [selectedJobs, setSelectedJobs] = useState<string[]>([]);
  const [selectedCases, setSelectedCases] = useState<string[]>([]);
  const [section, setSection] = useState<Section>("overview");
  const [jobFilter, setJobFilter] = useState<JobFilter>("all");
  const [caseSearch, setCaseSearch] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const refreshInFlight = useRef(false);
  const hasActiveJobs = jobs.some((job) =>
    job.status === "queued" || job.status === "running" || job.status === "waiting_for_captcha"
  );

  const refresh = useCallback(async () => {
    if (refreshInFlight.current) return;
    refreshInFlight.current = true;
    try {
      const response = await fetch(`${API}/dashboard`, { cache: "no-store" });
      if (!response.ok) throw await responseError(response, "The dashboard could not be refreshed.");
      const data = (await response.json()) as DashboardData;
      setJobs(data.jobs);
      setCases(data.cases);
      setError("");
    } catch {
      setError("Could not reach the API or database. Check the backend connection and try again.");
    } finally {
      refreshInFlight.current = false;
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = hasActiveJobs
      ? window.setInterval(() => {
          if (!document.hidden) void refresh();
        }, 5000)
      : undefined;
    const onVisibilityChange = () => {
      if (!document.hidden) void refresh();
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      if (timer !== undefined) window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [hasActiveJobs, refresh]);

  async function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setSubmitting(true);
    try {
      const response = await fetch(`${API}/jobs`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cnr: cnr.trim().toUpperCase() }),
      });
      if (!response.ok) throw await responseError(response, "Could not start the search.");
      setCnr("");
      setSection("jobs");
      setJobFilter("all");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not start the search.");
    } finally {
      setSubmitting(false);
    }
  }

  async function sendCaptcha(job: Job) {
    setError("");
    const captchaToken = job.captcha_token;
    if (!captchaToken || job.status !== "waiting_for_captcha") {
      setError("This CAPTCHA expired. Wait for the new challenge to load, then try again.");
      return;
    }
    if (submittedCaptchaTokens[job.id] === captchaToken) return;
    const answerKey = `${job.id}:${captchaToken}`;
    setSubmittedCaptchaTokens((current) => ({ ...current, [job.id]: captchaToken }));
    try {
      const response = await fetch(`${API}/jobs/${job.id}/captcha`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          answer: (captchaAnswers[answerKey] ?? "").trim(),
          captcha_token: captchaToken,
        }),
      });
      if (response.status === 409) {
        setSubmittedCaptchaTokens((current) => {
          const next = { ...current };
          delete next[job.id];
          return next;
        });
        setError("This CAPTCHA challenge expired or was already submitted. Refreshing its status…");
        await refresh();
        return;
      }
      if (!response.ok) throw await responseError(response, "Could not submit the CAPTCHA.");
      setCaptchaAnswers((current) => ({ ...current, [answerKey]: "" }));
      await refresh();
    } catch (reason) {
      setSubmittedCaptchaTokens((current) => {
        const next = { ...current };
        delete next[job.id];
        return next;
      });
      setError(reason instanceof Error ? reason.message : "Could not submit the CAPTCHA.");
    }
  }

  async function changeCaptcha(job: Job) {
    if (!job.captcha_token || refreshingCaptchas[job.id]) return;
    setError("");
    setRefreshingCaptchas((current) => ({ ...current, [job.id]: true }));
    try {
      const oldToken = job.captcha_token;
      const response = await fetch(`${API}/jobs/${job.id}/captcha/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ captcha_token: oldToken }),
      });
      if (!response.ok) throw await responseError(response, "Could not change the CAPTCHA.");

      for (let attempt = 0; attempt < 24; attempt += 1) {
        const jobResponse = await fetch(`${API}/jobs/${job.id}`, { cache: "no-store" });
        if (!jobResponse.ok) {
          throw await responseError(jobResponse, "The refreshed CAPTCHA could not be loaded.");
        }
        const updatedJob = (await jobResponse.json()) as Job;
        setJobs((current) => current.map((item) => item.id === job.id ? updatedJob : item));
        if (updatedJob.captcha_token && updatedJob.captcha_token !== oldToken) {
          setCaptchaAnswers((current) => {
            const next = { ...current };
            delete next[`${job.id}:${oldToken}`];
            return next;
          });
          return;
        }
        if (updatedJob.status !== "waiting_for_captcha") {
          throw new Error(updatedJob.error ?? "This search is no longer waiting for a CAPTCHA.");
        }
        await new Promise((resolve) => window.setTimeout(resolve, 500));
      }
      throw new Error("The new CAPTCHA has not arrived yet. Wait briefly and try again.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not change the CAPTCHA.");
    } finally {
      setRefreshingCaptchas((current) => {
        const next = { ...current };
        delete next[job.id];
        return next;
      });
    }
  }

  async function openCase(cnrValue: string) {
    try {
      const response = await fetch(`${API}/cases/${encodeURIComponent(cnrValue)}`, { cache: "no-store" });
      if (!response.ok) throw await responseError(response, "Case details could not be loaded.");
      setSelectedCase((await response.json()) as CaseRecord);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Case details could not be loaded.");
    }
  }

  async function deleteJobs(ids?: string[], clearAll = false) {
    const message = clearAll
      ? "Clear all queued and finished jobs? Running searches will be kept."
      : `Delete ${ids?.length ?? 0} selected job(s)? This cannot be undone.`;
    if (!window.confirm(message)) return;
    try {
      const response = await fetch(`${API}/jobs/delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(clearAll ? { clear_all: true } : { ids }),
      });
      if (!response.ok) throw await responseError(response, "Jobs could not be deleted.");
      setSelectedJobs([]);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Jobs could not be deleted.");
    }
  }

  async function deleteJob(job: Job) {
    if (!window.confirm(`Delete the search for ${job.cnr}? This cannot be undone.`)) return;
    try {
      const response = await fetch(`${API}/jobs/${job.id}`, { method: "DELETE" });
      if (!response.ok) throw await responseError(response, "This job could not be deleted.");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "This job could not be deleted.");
    }
  }

  async function retryJob(job: Job) {
    setError("");
    try {
      const response = await fetch(`${API}/jobs/${job.id}/retry`, { method: "POST" });
      if (!response.ok) throw await responseError(response, "This search could not be retried.");
      setSection("jobs");
      setJobFilter("all");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "This search could not be retried.");
    }
  }

  async function deleteCases(ids?: string[], clearAll = false) {
    const message = clearAll
      ? "Delete all saved cases and their stored order PDFs? This cannot be undone."
      : `Delete ${ids?.length ?? 0} selected saved case(s) and their stored order PDFs?`;
    if (!window.confirm(message)) return;
    try {
      const response = await fetch(`${API}/cases/delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(clearAll ? { clear_all: true } : { ids }),
      });
      if (!response.ok) throw await responseError(response, "Saved cases could not be deleted.");
      setSelectedCases([]);
      if (selectedCase && (clearAll || ids?.includes(selectedCase.id))) setSelectedCase(null);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Saved cases could not be deleted.");
    }
  }

  async function deleteCase(record: CaseRecord) {
    if (!window.confirm(`Delete saved case ${record.cnr} and its stored order PDFs?`)) return;
    try {
      const response = await fetch(`${API}/cases/${encodeURIComponent(record.cnr)}`, { method: "DELETE" });
      if (!response.ok) throw await responseError(response, "This saved case could not be deleted.");
      if (selectedCase?.id === record.id) setSelectedCase(null);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "This saved case could not be deleted.");
    }
  }

  const counts = useMemo(() => ({
    queued: jobs.filter((job) => job.status === "queued").length,
    running: jobs.filter((job) => job.status === "running" || job.status === "waiting_for_captcha").length,
    completed: jobs.filter((job) => job.status === "completed").length,
    failed: jobs.filter((job) => job.status === "failed").length,
  }), [jobs]);
  const statCards: { label: string; value: number; caption: string; style: string; filter: JobFilter }[] = [
    { label: "Active", value: counts.running + counts.queued, caption: "Running and waiting", style: "stat-blue", filter: "running" },
    { label: "Queued", value: counts.queued, caption: "Waiting to start", style: "stat-violet", filter: "queued" },
    { label: "Completed", value: counts.completed, caption: "Searches saved", style: "stat-green", filter: "completed" },
    { label: "Failed", value: counts.failed, caption: "Review or retry", style: "stat-red", filter: "failed" },
  ];

  const visibleJobs = useMemo(() => jobs.filter((job) => {
    if (jobFilter === "running") return job.status === "running" || job.status === "waiting_for_captcha";
    return jobFilter === "all" || job.status === jobFilter;
  }), [jobFilter, jobs]);

  const visibleCases = useMemo(() => {
    const term = caseSearch.trim().toLowerCase();
    return term
      ? cases.filter((record) => `${record.cnr} ${record.title} ${record.court}`.toLowerCase().includes(term))
      : cases;
  }, [caseSearch, cases]);

  const deletableJobIds = visibleJobs
    .filter((job) => job.status !== "running" && job.status !== "waiting_for_captcha")
    .map((job) => job.id);
  const allJobsSelected = deletableJobIds.length > 0 && deletableJobIds.every((id) => selectedJobs.includes(id));
  const allCasesSelected = visibleCases.length > 0 && visibleCases.every((record) => selectedCases.includes(record.id));

  function toggleSelection(current: string[], id: string): string[] {
    return current.includes(id) ? current.filter((value) => value !== id) : [...current, id];
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a href="#" className="brand" onClick={(event) => { event.preventDefault(); setSection("overview"); }}>
          <span className="brand-mark">e</span>
          <span><strong>eCourts</strong><small>CASE DESK</small></span>
        </a>
        <p className="nav-caption">WORKSPACE</p>
        <nav className="side-nav" aria-label="Main navigation">
          {([
            ["overview", "Overview", "OV"],
            ["jobs", "Search jobs", "JB"],
            ["cases", "Saved cases", "CS"],
          ] as const).map(([id, label, icon]) => (
            <button key={id} onClick={() => setSection(id)} className={`nav-link ${section === id ? "nav-link-active" : ""}`}>
              <span className="nav-icon">{icon}</span>{label}
              {id === "jobs" && counts.running + counts.queued > 0 && (
                <span className="nav-count">{counts.running + counts.queued}</span>
              )}
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <span className="connection-dot" />
          <span>Live workspace</span>
          <a href="https://services.ecourts.gov.in/" target="_blank" rel="noreferrer" aria-label="Open the official eCourts portal" className="portal-link">↗</a>
        </div>
      </aside>

      <main className="main-panel">
        <header className="topbar">
          <div className="breadcrumb">Workspace <span>/</span> <strong>{section === "overview" ? "Overview" : section === "jobs" ? "Search jobs" : "Saved cases"}</strong></div>
          <div className="topbar-right">
            <span className="live-label"><span className="connection-dot" /> Updates every few seconds</span>
            <span className="avatar">CD</span>
          </div>
        </header>

        <div className="content">
          {error && (
            <div role="alert" className="alert-error">
              <span>{error}</span>
              <button onClick={() => setError("")} aria-label="Dismiss error">×</button>
            </div>
          )}

          <section className="page-heading">
            <div>
              <p className="eyebrow">{section === "overview" ? "CASE MANAGEMENT" : section === "jobs" ? "AUTOMATION CENTER" : "CASE LIBRARY"}</p>
              <h1>{section === "overview" ? "Good day. Your case desk is ready." : section === "jobs" ? "Search jobs" : "Saved cases"}</h1>
              <p className="subheading">
                {section === "overview" ? "Search public eCourts records and keep every result organized." : section === "jobs" ? "Track queue position, progress, CAPTCHA requests and outcomes." : "Review extracted case history and downloaded court documents."}
              </p>
            </div>
            <a className="source-link" href="https://services.ecourts.gov.in/" target="_blank" rel="noreferrer">Official eCourts portal <span>↗</span></a>
          </section>

          <section className="search-card">
            <div className="search-icon" aria-hidden="true">⌕</div>
            <div className="search-copy">
              <h2>Start a case search</h2>
              <p>Enter the 16-character CNR. You can queue another search while existing jobs run.</p>
            </div>
            <form onSubmit={submitSearch} className="search-form">
              <label htmlFor="cnr" className="sr-only">16-character CNR number</label>
              <input
                id="cnr"
                value={cnr}
                onChange={(event) => setCnr(event.target.value.toUpperCase())}
                maxLength={16}
                minLength={16}
                required
                pattern="[A-Za-z0-9]{16}"
                placeholder="e.g. MHAU019999992015"
                autoComplete="off"
                aria-describedby="search-help"
              />
              <button disabled={submitting} className="primary-button">
                {submitting ? <><span className="button-spinner" /> Adding…</> : <>Search CNR <span>→</span></>}
              </button>
            </form>
            <p id="search-help" className="search-note"><span>i</span> CAPTCHA is entered manually from the official portal. Verification is never bypassed.</p>
          </section>

          {section === "overview" && (
            <>
              <section className="stats-grid" aria-label="Job statistics">
                {statCards.map((stat) => (
                  <button key={stat.label} onClick={() => { setSection("jobs"); setJobFilter(stat.filter); }} className={`stat-card ${stat.style}`}>
                    <span className="stat-label">{stat.label}</span>
                    <strong>{stat.value}</strong>
                    <span className="stat-caption">{stat.caption}<span>↗</span></span>
                  </button>
                ))}
              </section>

              <div className="overview-grid">
                <section className="panel">
                  <div className="panel-heading">
                    <div><h2>Recent searches</h2><p>Your latest automation activity</p></div>
                    <button className="text-button" onClick={() => { setSection("jobs"); setJobFilter("all"); }}>View all <span>→</span></button>
                  </div>
                  {loading && jobs.length === 0 ? <JobSkeleton /> : jobs.length === 0 ? <EmptyState title="No searches yet" text="Add a CNR above to begin your first search." /> : (
                    <div className="compact-list">
                      {jobs.slice(0, 5).map((job) => (
                        <div key={job.id} className="compact-job">
                          <div className="job-avatar">{job.cnr.slice(0, 2)}</div>
                          <div className="compact-job-main"><strong>{job.cnr}</strong><span>{formatDate(job.created_at)}</span></div>
                          <JobStatusBadge job={job} />
                        </div>
                      ))}
                    </div>
                  )}
                </section>

                <section className="panel">
                  <div className="panel-heading">
                    <div><h2>Saved cases</h2><p>{cases.length} case records in your library</p></div>
                    <button className="text-button" onClick={() => setSection("cases")}>Open library <span>→</span></button>
                  </div>
                  {loading && cases.length === 0 ? <CaseSkeleton /> : cases.length === 0 ? <EmptyState title="Your library is empty" text="Successful searches are saved here automatically." /> : (
                    <div className="compact-list">
                      {cases.slice(0, 4).map((record) => (
                        <button key={record.id} onClick={() => void openCase(record.cnr)} className="compact-case">
                          <span className="case-file-icon">C</span>
                          <span><strong>{record.title || record.cnr}</strong><small>{record.cnr}</small></span>
                          <span className="row-arrow">→</span>
                        </button>
                      ))}
                    </div>
                  )}
                </section>
              </div>
              <section className="trust-note"><span>i</span><p>Case information is retrieved from the public eCourts portal. Verify records against the official source; portal availability and page structure may change.</p></section>
            </>
          )}

          {section === "jobs" && (
            <section className="panel jobs-panel">
              <div className="panel-heading jobs-heading">
                <div><h2>Automation jobs</h2><p>Failed searches stay separate from completed and queued work.</p></div>
                <button className="quiet-button" onClick={() => void deleteJobs(undefined, true)}>Clear all</button>
              </div>
              <div className="filter-row" role="tablist" aria-label="Filter jobs">
                {jobFilters.map((filter) => {
                  const count = filter.id === "all" ? jobs.length : filter.id === "running" ? counts.running : counts[filter.id];
                  return (
                    <button key={filter.id} role="tab" aria-selected={jobFilter === filter.id} className={`filter-tab ${jobFilter === filter.id ? "filter-tab-active" : ""}`} onClick={() => { setJobFilter(filter.id); setSelectedJobs([]); }}>
                      {filter.label}<span>{count}</span>
                    </button>
                  );
                })}
              </div>
              <div className="bulk-toolbar">
                <label className="select-label">
                  <input type="checkbox" checked={allJobsSelected} onChange={() => setSelectedJobs(allJobsSelected ? selectedJobs.filter((id) => !deletableJobIds.includes(id)) : Array.from(new Set([...selectedJobs, ...deletableJobIds])))} />
                  Select all
                </label>
                <button className="danger-text" disabled={selectedJobs.length === 0} onClick={() => void deleteJobs(selectedJobs)}>Delete selected{selectedJobs.length ? ` (${selectedJobs.length})` : ""}</button>
              </div>
              {loading && jobs.length === 0 ? <JobSkeleton /> : visibleJobs.length === 0 ? (
                <EmptyState title={`No ${jobFilter === "all" ? "" : `${jobFilter} `}jobs`} text={jobFilter === "failed" ? "Search failures will appear here with a reason and retry option." : "New CNR searches and their status updates will appear here."} />
              ) : (
                <div className="job-list">
                  {visibleJobs.map((job) => {
                    const answerKey = `${job.id}:${job.captcha_token}`;
                    const answer = captchaAnswers[answerKey] ?? "";
                    const isActive = job.status === "running" || job.status === "waiting_for_captcha";
                    return (
                      <article key={job.id} className="job-card">
                        <div className="job-card-top">
                          <label className="job-select">
                            <input type="checkbox" checked={selectedJobs.includes(job.id)} disabled={isActive} onChange={() => setSelectedJobs((current) => toggleSelection(current, job.id))} aria-label={`Select job ${job.cnr}`} />
                          </label>
                          <div className="job-card-content">
                            <div className="job-title-row">
                              <div><span className="job-cnr">{job.cnr}</span><span className="job-created">Added {formatDate(job.created_at)}</span></div>
                              <JobStatusBadge job={job} />
                            </div>

                            {job.status === "queued" && (
                              <div className="queue-info">
                                <span>Position <strong>#{job.queue_position ?? "—"}</strong></span>
                                <span>Waiting <strong>{formatDuration(job.waiting_seconds)}</strong></span>
                                {job.estimated_wait_seconds !== null && <span>Est. start <strong>~{formatDuration(job.estimated_wait_seconds)}</strong></span>}
                              </div>
                            )}

                            {(job.status === "running" || job.status === "waiting_for_captcha") && (
                              <div className="progress-area">
                                <div className="progress-copy"><span>{job.status === "waiting_for_captcha" ? "Waiting for your CAPTCHA" : "Searching the official portal"}</span><strong>{job.progress}%</strong></div>
                                <div className="progress-track"><span style={{ width: `${job.progress}%` }} /></div>
                              </div>
                            )}

                            {job.status === "waiting_for_captcha" && (
                              <div className="captcha-box">
                                <div><strong>Manual verification required</strong><p>Enter the characters shown in this official portal challenge.</p></div>
                                {job.error && <p className="captcha-alert">{job.error}</p>}
                                <div className="captcha-visual">
                                  {job.captcha_token ? (
                                    // eslint-disable-next-line @next/next/no-img-element
                                    <img key={job.captcha_token} src={`${API}/jobs/${job.id}/captcha-image?token=${encodeURIComponent(job.captcha_token)}`} alt="Official eCourts CAPTCHA challenge" className="captcha-image" />
                                  ) : (
                                    <span className="captcha-placeholder" role="status">Preparing challenge…</span>
                                  )}
                                  <button type="button" className="captcha-refresh-button" disabled={!job.captcha_token || Boolean(refreshingCaptchas[job.id])} onClick={() => void changeCaptcha(job)}>
                                    {refreshingCaptchas[job.id] ? "Changing…" : "Change CAPTCHA ↻"}
                                  </button>
                                </div>
                                <div className="captcha-entry">
                                  <label htmlFor={`captcha-${job.id}`} className="sr-only">Six-character CAPTCHA answer</label>
                                  <input id={`captcha-${job.id}`} value={answer} maxLength={CAPTCHA_LENGTH} pattern="[A-Za-z0-9]{6}" required autoComplete="off" autoCapitalize="none" spellCheck={false} onChange={(event) => setCaptchaAnswers((current) => ({ ...current, [answerKey]: event.target.value.trim() }))} />
                                  <button disabled={!job.captcha_token || Boolean(refreshingCaptchas[job.id]) || submittedCaptchaTokens[job.id] === job.captcha_token || answer.length !== CAPTCHA_LENGTH} onClick={() => void sendCaptcha(job)}>{submittedCaptchaTokens[job.id] === job.captcha_token ? "Submitting…" : <>Continue <span>→</span></>}</button>
                                </div>
                                <small>Six characters · entered only by you</small>
                              </div>
                            )}

                            {job.status === "completed" && (
                              <div className="job-success">
                                <span>Case details saved successfully.</span>
                                <button onClick={() => void openCase(job.cnr)}>View case details →</button>
                              </div>
                            )}

                            {job.status === "failed" && (
                              <div className="failure-box">
                                <div className="failure-heading"><span>{failureLabels[job.error_category ?? ""] ?? "Search failed"}</span><span className="failure-category">{job.error_category?.replaceAll("_", " ") ?? "unknown"}</span></div>
                                <p>{job.error ?? "The search did not complete. Review the technical details or retry."}</p>
                                <div className="failure-actions">
                                  {["captcha_timeout", "captcha_image_error", "network_error", "portal_timeout", "browser_error", "database_error", "storage_error", "interrupted", "search_error", "portal_response"].includes(job.error_category ?? "") && <button className="retry-button" onClick={() => void retryJob(job)}>Retry search ↻</button>}
                                  {job.technical_error && <details><summary>Technical details</summary><pre>{job.technical_error}</pre></details>}
                                </div>
                              </div>
                            )}
                          </div>
                          <button aria-label={`Delete job ${job.cnr}`} className="icon-delete" disabled={isActive} onClick={() => void deleteJob(job)}>×</button>
                        </div>
                      </article>
                    );
                  })}
                </div>
              )}
            </section>
          )}

          {section === "cases" && (
            <section className="panel cases-panel">
              <div className="panel-heading cases-heading">
                <div><h2>Your saved cases</h2><p>Case details, procedural history and available orders.</p></div>
                <button className="quiet-button" onClick={() => void deleteCases(undefined, true)}>Clear all</button>
              </div>
              <div className="case-toolbar">
                <label className="case-search"><span>⌕</span><input value={caseSearch} onChange={(event) => setCaseSearch(event.target.value)} placeholder="Search CNR, title or court" aria-label="Search saved cases" /></label>
                <label className="select-label"><input type="checkbox" checked={allCasesSelected} onChange={() => setSelectedCases(allCasesSelected ? selectedCases.filter((id) => !visibleCases.some((record) => record.id === id)) : Array.from(new Set([...selectedCases, ...visibleCases.map((record) => record.id)])))} /> Select all</label>
                <button className="danger-text" disabled={selectedCases.length === 0} onClick={() => void deleteCases(selectedCases)}>Delete selected{selectedCases.length ? ` (${selectedCases.length})` : ""}</button>
              </div>
              {loading && cases.length === 0 ? <CaseSkeleton /> : visibleCases.length === 0 ? (
                <EmptyState title={caseSearch ? "No matching cases" : "No saved cases yet"} text={caseSearch ? "Try another CNR, case title or court name." : "Completed searches with case details are saved here."} />
              ) : (
                <div className="saved-case-list">
                  {visibleCases.map((record) => (
                    <article key={record.id} className="saved-case-card">
                      <input type="checkbox" checked={selectedCases.includes(record.id)} onChange={() => setSelectedCases((current) => toggleSelection(current, record.id))} aria-label={`Select saved case ${record.cnr}`} />
                      <button className="saved-case-main" onClick={() => void openCase(record.cnr)}>
                        <span className="case-file-icon">C</span>
                        <span className="saved-case-copy"><strong>{record.title || "Case record"}</strong><span>{record.cnr}</span><small>{record.court || "Court not listed"} · Updated {formatDate(record.last_fetched_at)}</small></span>
                        <span className="case-metadata">{record.events.length} history items <i>·</i> {record.documents.length} documents</span>
                      </button>
                      <button className="icon-delete" aria-label={`Delete saved case ${record.cnr}`} onClick={() => void deleteCase(record)}>×</button>
                    </article>
                  ))}
                </div>
              )}
            </section>
          )}

          {selectedCase && (
            <section className="case-detail panel">
              <div className="case-detail-header">
                <div><p className="eyebrow">CASE DETAILS</p><p className="detail-cnr">{selectedCase.cnr}</p><h2>{selectedCase.title || "Case record"}</h2><p>{selectedCase.court} {selectedCase.status && `· ${selectedCase.status}`}</p></div>
                <button className="quiet-button" onClick={() => setSelectedCase(null)}>Close details</button>
              </div>
              <div className="detail-columns">
                <div><h3>Case history <span>{selectedCase.events.length}</span></h3>
                  {selectedCase.events.length === 0 ? <p className="muted-copy">No case history rows were available.</p> : selectedCase.events.map((event, index) => (
                    <div key={`${event.event_date}-${index}`} className="history-item"><span className="history-dot" /><strong>{event.event_date}</strong><p>{event.description}</p></div>
                  ))}
                </div>
                <div><h3>Orders & judgments <span>{selectedCase.documents.length}</span></h3>
                  {selectedCase.documents.length === 0 ? <p className="muted-copy">No PDF orders were found.</p> : selectedCase.documents.map((document) => (
                    <a key={document.id} href={`${API}/documents/${document.id}`} target="_blank" rel="noreferrer" className="document-link"><span>PDF</span><strong>{document.title}</strong><i>↗</i></a>
                  ))}
                  <h3 className="fields-title">Extracted case fields</h3>
                  <dl className="detail-fields">{Object.entries(selectedCase.details).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl>
                </div>
              </div>
            </section>
          )}

          <footer className="footer">eCourts Case Desk <span>·</span> Public portal data may change <span>·</span> Verify information at the official source</footer>
        </div>
      </main>
    </div>
  );
}

function JobStatusBadge({ job }: { job: Job }) {
  const label = job.status === "waiting_for_captcha" ? "Needs CAPTCHA" : job.status.replaceAll("_", " ");
  return <span className={`status-badge ${statusStyles[job.status]}`}><span />{label}</span>;
}

function EmptyState({ title, text }: { title: string; text: string }) {
  return <div className="empty-state"><span className="empty-icon">⌕</span><strong>{title}</strong><p>{text}</p></div>;
}

function JobSkeleton() {
  return <div className="skeleton-list" aria-label="Loading jobs"><span /><span /><span /></div>;
}

function CaseSkeleton() {
  return <div className="skeleton-list" aria-label="Loading saved cases"><span /><span /><span /></div>;
}
