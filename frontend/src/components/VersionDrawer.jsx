import React, { useCallback, useEffect, useState } from "react";
import { Download, Eye, RotateCcw, RotateCw, Upload, X } from "lucide-react";
import { apiFetch, openRawPdf } from "../api";
import ProgressBar from "./ProgressBar";

const STATUS = {
  queued: "bg-slate-100 text-slate-700",
  processing: "bg-blue-100 text-blue-700",
  ready: "bg-emerald-100 text-emerald-800",
  failed: "bg-rose-100 text-rose-800",
};

function fmt(ts) {
  return ts ? new Date(ts).toLocaleString() : "";
}

export default function VersionDrawer({ doc, jobs, onClose, onChanged, onPreview }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [file, setFile] = useState(null);

  const load = useCallback(async () => {
    try {
      setData(await apiFetch(`/api/documents/${doc.id}/versions`));
      setError("");
    } catch (err) {
      setError(err.message);
    }
  }, [doc.id]);

  useEffect(() => {
    load();
  }, [load]);

  // Reload when a job for this document finishes
  const finished = Object.values(jobs).filter((j) => j.document_id === doc.id && ["succeeded", "failed"].includes(j.status)).length;
  useEffect(() => {
    if (finished) load();
  }, [finished, load]);

  const current = data?.versions.find((v) => v.is_current);

  async function act(fn) {
    setBusy(true);
    setError("");
    try {
      await fn();
      await load();
      onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  function makeCurrent(v) {
    if (note.trim().length < 3) {
      setError("Write a short reason (3+ characters) before rolling back.");
      return;
    }
    act(async () => {
      await apiFetch(`/api/documents/${doc.id}/rollback`, {
        method: "POST",
        body: { version_id: v.id, expected_current_version_id: current?.id ?? null, note: note.trim() },
      });
      setNote("");
    });
  }

  function uploadVersion(e) {
    e.preventDefault();
    if (!file) return;
    act(async () => {
      const fd = new FormData();
      fd.append("file", file);
      if (note.trim()) fd.append("change_note", note.trim());
      await apiFetch(`/api/documents/${doc.id}/versions`, { method: "POST", body: fd });
      setFile(null);
      setNote("");
      e.target.reset();
    });
  }

  return (
    <div className="fixed inset-0 z-40 bg-slate-950/40 flex justify-end" onClick={onClose}>
      <div className="w-full max-w-2xl h-full bg-white shadow-2xl flex flex-col" onClick={(e) => e.stopPropagation()}>
        <div className="px-4 py-3 border-b border-slate-200 flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">{doc.title}: version history</h2>
            <p className="text-[11px] text-slate-500">
              Answers use the current version only. Older versions stay stored, so rollback is instant.
            </p>
          </div>
          <button onClick={onClose} className="p-1.5 rounded hover:bg-slate-100"><X className="w-4 h-4" /></button>
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-4 text-xs">
          {error && <div className="p-2 rounded bg-rose-50 border border-rose-200 text-rose-700">{error}</div>}

          <form onSubmit={uploadVersion} className="p-3 rounded-lg border border-slate-200 bg-slate-50 space-y-2">
            <div className="font-semibold text-slate-800 flex items-center gap-1.5">
              <Upload className="w-3.5 h-3.5" /> Upload corrected version
            </div>
            <input type="file" accept=".pdf" onChange={(e) => setFile(e.target.files?.[0] || null)} />
            <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={500}
              placeholder="Change note / rollback reason"
              className="w-full border border-slate-300 rounded px-2 py-1.5" />
            <button disabled={busy || !file} className="px-3 py-1.5 rounded bg-slate-900 text-white disabled:opacity-40">
              Upload new version
            </button>
          </form>

          {!data ? (
            <div className="text-slate-400">Loading...</div>
          ) : (
            <div className="space-y-2">
              {data.versions.map((v) => {
                const live = jobs[v.id];
                const job = live && ["queued", "running"].includes(live.status)
                  ? live
                  : ["queued", "processing"].includes(v.status) ? { stage: v.job_stage, progress: v.job_progress } : null;
                const older = current && v.version_no < current.version_no;
                return (
                  <div key={v.id} className={`p-3 rounded-lg border ${v.is_current ? "border-emerald-400 bg-emerald-50/40" : "border-slate-200"}`}>
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-semibold text-slate-900">v{v.version_no}</span>
                        {v.is_current && <span className="px-1.5 py-0.5 rounded bg-emerald-600 text-white text-[10px]">CURRENT</span>}
                        <span className={`px-1.5 py-0.5 rounded-full capitalize ${STATUS[v.status]}`}>{v.status}</span>
                      </div>
                      <div className="flex items-center gap-1.5">
                        {v.status === "ready" && (
                          <>
                            <button title="View" onClick={() => onPreview({ doc_id: doc.id, doc_title: doc.title, page_number: 1,
                              chunk_id: null, version_id: v.id, version_label: `v${v.version_no}`, snippet: "" })}
                              className="p-1 rounded border border-slate-300 hover:bg-slate-100"><Eye className="w-3.5 h-3.5" /></button>
                            <button title="Download" onClick={() => openRawPdf({ docId: doc.id, versionId: v.id }).catch((e) => setError(e.message))}
                              className="p-1 rounded border border-slate-300 hover:bg-slate-100"><Download className="w-3.5 h-3.5" /></button>
                          </>
                        )}
                        {v.status === "ready" && !v.is_current && (
                          <button disabled={busy} onClick={() => makeCurrent(v)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded bg-amber-500 text-slate-950 font-medium disabled:opacity-40">
                            {older ? <RotateCcw className="w-3.5 h-3.5" /> : <RotateCw className="w-3.5 h-3.5" />}
                            {older ? "Roll back to this" : "Make current"}
                          </button>
                        )}
                        {v.status === "failed" && (
                          <button disabled={busy}
                            onClick={() => act(() => apiFetch(`/api/documents/${doc.id}/versions/${v.id}/retry`, { method: "POST" }))}
                            className="px-2 py-1 rounded border border-slate-300 hover:bg-slate-100">Retry</button>
                        )}
                      </div>
                    </div>
                    <div className="mt-1 text-slate-600">
                      {v.original_filename} · {v.page_count ? `${v.page_count} pages · ` : ""}effective {v.effective_date}
                    </div>
                    <div className="text-[11px] text-slate-400">
                      Uploaded {fmt(v.created_at)}{v.uploaded_by ? ` by ${v.uploaded_by}` : ""}
                      {v.change_note ? ` — “${v.change_note}”` : ""}
                    </div>
                    {v.error_reason && <div className="mt-1 text-rose-600">{v.error_reason}</div>}
                    <ProgressBar job={job} />
                  </div>
                );
              })}
            </div>
          )}

          {data?.events?.length > 0 && (
            <div>
              <div className="font-semibold text-slate-700 mb-1">Audit trail</div>
              <ul className="space-y-1 text-slate-600">
                {data.events.map((e) => (
                  <li key={e.id}>
                    <span className="text-slate-400">{fmt(e.created_at)}</span>{" "}
                    <span className="font-medium">{e.event_type.replace("_", " ")}</span>
                    {e.from_version_no || e.to_version_no ? ` v${e.from_version_no ?? "–"} → v${e.to_version_no ?? "–"}` : ""}
                    {e.actor ? ` by ${e.actor}` : ""}
                    {e.note ? ` — ${e.note}` : ""}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
