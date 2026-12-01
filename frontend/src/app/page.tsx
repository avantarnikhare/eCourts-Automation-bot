"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";

const API = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000/api/v1";
const CAPTCHA_LENGTH = 6;
const CAPTCHA_PATTERN = `[A-Za-z0-9]{${CAPTCHA_LENGTH}}`;

type Job = {
  id: string;
  cnr: string;
  status: string;
  error: string | null;
  case_id: string | null;
  captcha_token: string | null;
  created_at: string;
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

const statusStyles: Record<string, string> = {
  queued: "bg-slate-100 text-slate-700",
  waiting_for_captcha: "bg-amber-100 text-amber-800",
  completed: "bg-emerald-100 text-emerald-800",
  failed: "bg-rose-100 text-rose-800",
};

export default function Home() {
  const [cnr, setCnr] = useState("");
  const [jobs, setJobs] = useState<Job[]>([]);
  const [cases, setCases] = useState<CaseRecord[]>([]);
  const [selectedCase, setSelectedCase] = useState<CaseRecord | null>(null);
  const [captchaAnswers, setCaptchaAnswers] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [jobResponse, caseResponse] = await Promise.all([
        fetch(`${API}/jobs`, { cache: "no-store" }),
        fetch(`${API}/cases`, { cache: "no-store" }),
      ]);
      if (!jobResponse.ok || !caseResponse.ok) throw new Error("The API returned an error.");
      setJobs(await jobResponse.json());
      setCases(await caseResponse.json());
      setError("");
    } catch {
      setError("Could not reach the local API. Start the backend and PostgreSQL, then refresh.");
    }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 2500);
    return () => window.clearInterval(timer);
  }, [refresh]);

  async function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setLoading(true);
    try {
      const response = await fetch(`${API}/jobs`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cnr: cnr.trim().toUpperCase() }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.detail ?? "Could not start the search.");
      setCnr("");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not start the search.");
    } finally {
      setLoading(false);
    }
  }

  async function sendCaptcha(jobId: string) {
    setError("");
    const job = jobs.find((item) => item.id === jobId);
    if (!job?.captcha_token) {
      setError("This CAPTCHA has expired. Wait for the fresh challenge to appear, then try again.");
      return;
    }
    const answerKey = `${jobId}:${job.captcha_token}`;
    try {
      const response = await fetch(`${API}/jobs/${jobId}/captcha`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          answer: captchaAnswers[answerKey] ?? "",
          captcha_token: job.captcha_token,
        }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.detail ?? "Could not submit CAPTCHA.");
      setCaptchaAnswers((current) => ({ ...current, [answerKey]: "" }));
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not submit CAPTCHA.");
    }
  }

  async function openCase(cnrValue: string) {
    try {
      const response = await fetch(`${API}/cases/${encodeURIComponent(cnrValue)}`, { cache: "no-store" });
      if (!response.ok) throw new Error("Case details could not be loaded.");
      setSelectedCase(await response.json());
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Case details could not be loaded.");
    }
  }

  const activeJobs = jobs.filter((job) => ["queued", "waiting_for_captcha", "running"].includes(job.status));

  return (
    <main className="min-h-screen">
      <header className="bg-navy text-white">
        <div className="mx-auto flex max-w-7xl items-center justify-between px-6 py-5">
          <div>
            <p className="text-xs font-semibold uppercase tracking-[0.2em] text-sky-200">Local workspace</p>
            <h1 className="mt-1 text-xl font-bold">eCourts Case Desk</h1>
          </div>
          <a className="text-sm text-sky-100 underline-offset-4 hover:underline" href="https://services.ecourts.gov.in/" target="_blank" rel="noreferrer">
            Official portal ↗
          </a>
        </div>
      </header>

      <div className="mx-auto max-w-7xl space-y-6 px-6 py-8">
        {error && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">{error}</div>}

        <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
          <div className="mb-5">
            <h2 className="text-lg font-bold">Search by CNR</h2>
            <p className="mt-1 text-sm text-slate-600">Enter the 16-character CNR shown on the official eCourts portal.</p>
          </div>
          <form onSubmit={submitSearch} className="flex flex-col gap-3 sm:flex-row">
            <label htmlFor="cnr" className="sr-only">CNR number</label>
            <input id="cnr" value={cnr} onChange={(event) => setCnr(event.target.value)} maxLength={16} minLength={16} required
              pattern="[A-Za-z0-9]{16}" placeholder="e.g. MHAU019999992015" autoComplete="off"
              className="min-h-12 flex-1 rounded-lg border border-slate-300 px-4 font-mono uppercase outline-none focus:border-sky-700 focus:ring-2 focus:ring-sky-100" />
            <button disabled={loading} className="min-h-12 rounded-lg bg-sky-800 px-6 font-semibold text-white hover:bg-sky-900 disabled:opacity-60">
              {loading ? "Starting…" : "Start search"}
            </button>
          </form>
          <p className="mt-3 text-xs text-slate-500">The official portal CAPTCHA must be entered manually. This tool does not bypass verification.</p>
        </section>

        <div className="grid gap-6 lg:grid-cols-[1.05fr_0.95fr]">
          <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
            <div className="mb-4 flex items-center justify-between">
              <h2 className="text-lg font-bold">Automation jobs</h2>
              <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-medium text-slate-600">{activeJobs.length} active</span>
            </div>
            <div className="space-y-3">
              {jobs.length === 0 && <p className="rounded-lg bg-slate-50 p-4 text-sm text-slate-500">No searches yet.</p>}
              {jobs.map((job) => (
                <article key={job.id} className="rounded-lg border border-slate-200 p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono text-sm font-semibold">{job.cnr}</span>
                    <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${statusStyles[job.status] ?? "bg-slate-100 text-slate-700"}`}>
                      {job.status.replaceAll("_", " ")}
                    </span>
                  </div>
                  {job.status === "waiting_for_captcha" && (
                    <div className="mt-4 rounded-lg bg-amber-50 p-4">
                      <p className="text-sm font-medium text-amber-900">Enter the CAPTCHA displayed by the official portal</p>
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img key={job.captcha_token ?? job.id} src={`${API}/jobs/${job.id}/captcha-image?token=${encodeURIComponent(job.captcha_token ?? "")}`} alt="eCourts CAPTCHA challenge" className="mt-3 h-16 max-w-full rounded border border-amber-200 bg-white object-contain" />
                      <div className="mt-3 flex gap-2">
                        <input aria-label="CAPTCHA answer" value={captchaAnswers[`${job.id}:${job.captcha_token}`] ?? ""} maxLength={CAPTCHA_LENGTH}
                          pattern={CAPTCHA_PATTERN} required autoComplete="off" autoCapitalize="off" spellCheck={false}
                          onChange={(event) => setCaptchaAnswers((current) => ({ ...current, [`${job.id}:${job.captcha_token}`]: event.target.value }))}
                          className="min-h-10 w-40 rounded border border-amber-300 px-3 font-mono" />
                        <button disabled={!job.captcha_token || (captchaAnswers[`${job.id}:${job.captcha_token}`] ?? "").length !== CAPTCHA_LENGTH}
                          onClick={() => void sendCaptcha(job.id)} className="rounded bg-amber-800 px-4 text-sm font-semibold text-white hover:bg-amber-900 disabled:opacity-60">Continue</button>
                      </div>
                    </div>
                  )}
                  {job.status === "running" && <p className="mt-3 text-sm text-sky-800">CAPTCHA submitted. Waiting for the portal response…</p>}
                  {job.status === "completed" && (
                    <div className="mt-3 flex items-center justify-between gap-3 text-sm text-emerald-800">
                      <span>Portal response saved to PostgreSQL.</span>
                      <button onClick={() => void openCase(job.cnr)} className="font-semibold underline underline-offset-2">View case details</button>
                    </div>
                  )}
                  {job.error && <p className="mt-3 text-sm text-rose-700">{job.error}</p>}
                  <p className="mt-2 text-xs text-slate-400">{new Date(job.created_at).toLocaleString()}</p>
                </article>
              ))}
            </div>
          </section>

          <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
            <div className="mb-4 flex items-center justify-between">
              <h2 className="text-lg font-bold">Saved cases</h2>
              <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-medium text-slate-600">{cases.length} records</span>
            </div>
            <div className="space-y-2">
              {cases.length === 0 && <p className="rounded-lg bg-slate-50 p-4 text-sm text-slate-500">Completed searches will appear here.</p>}
              {cases.map((record) => (
                <button key={record.id} onClick={() => void openCase(record.cnr)} className="w-full rounded-lg border border-slate-200 p-4 text-left hover:border-sky-300 hover:bg-sky-50">
                  <span className="block font-mono text-sm font-semibold">{record.cnr}</span>
                  <span className="mt-1 block truncate text-sm text-slate-600">{record.title || "Case details"}</span>
                  <span className="mt-2 block text-xs text-slate-400">Updated {new Date(record.last_fetched_at).toLocaleString()}</span>
                </button>
              ))}
            </div>
          </section>
        </div>

        {selectedCase && (
          <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <p className="font-mono text-sm text-sky-800">{selectedCase.cnr}</p>
                <h2 className="mt-1 text-lg font-bold">{selectedCase.title}</h2>
                <p className="mt-1 text-sm text-slate-600">{selectedCase.court} {selectedCase.status && `· ${selectedCase.status}`}</p>
              </div>
              <button onClick={() => setSelectedCase(null)} className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-50">Close</button>
            </div>
            <div className="mt-5 grid gap-6 md:grid-cols-2">
              <div>
                <h3 className="font-semibold">Case history</h3>
                <div className="mt-2 space-y-2">
                  {selectedCase.events.length === 0 && <p className="text-sm text-slate-500">No history rows were available.</p>}
                  {selectedCase.events.map((event, index) => (
                    <div key={`${event.event_date}-${index}`} className="rounded border border-slate-100 p-3 text-sm">
                      <span className="font-medium">{event.event_date}</span><p className="mt-1 text-slate-600">{event.description}</p>
                    </div>
                  ))}
                </div>
              </div>
              <div>
                <h3 className="font-semibold">Orders and judgments</h3>
                <div className="mt-2 space-y-2">
                  {selectedCase.documents.length === 0 && <p className="text-sm text-slate-500">No PDF orders were found.</p>}
                  {selectedCase.documents.map((document) => (
                    <a key={document.id} href={`${API}/documents/${document.id}`} target="_blank" rel="noreferrer"
                      className="block rounded border border-slate-100 p-3 text-sm text-sky-800 hover:bg-sky-50">
                      {document.title} <span aria-hidden="true">↗</span>
                    </a>
                  ))}
                </div>
                <h3 className="mt-5 font-semibold">Extracted case fields</h3>
                <dl className="mt-2 space-y-2">
                  {Object.entries(selectedCase.details).map(([key, value]) => (
                    <div key={key} className="grid grid-cols-[minmax(0,0.8fr)_minmax(0,1.2fr)] gap-3 border-b border-slate-100 pb-2 text-sm">
                      <dt className="text-slate-500">{key}</dt><dd className="break-words">{value}</dd>
                    </div>
                  ))}
                </dl>
              </div>
            </div>
          </section>
        )}
      </div>
      <footer className="mx-auto max-w-7xl px-6 pb-8 text-xs text-slate-500">Local-only tool · Public portal data may change · Verify records against the official source</footer>
    </main>
  );
}
