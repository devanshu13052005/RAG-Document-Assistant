import React, { useCallback, useEffect, useRef, useState } from "react";
import { Eye, History, RefreshCw, Shield, Upload } from "lucide-react";
import { apiFetch, subscribeIngestion } from "../api";
import VersionDrawer from "./VersionDrawer";
import AccessDrawer from "./AccessDrawer";
import ProgressBar from "./ProgressBar";

const STATUS_COLORS = {
  queued: "bg-slate-100 text-slate-700",
  processing: "bg-blue-100 text-blue-700",
  ready: "bg-emerald-100 text-emerald-800",
  failed: "bg-rose-100 text-rose-800",
};

const today = () => new Date().toISOString().slice(0, 10);

export default function AdminDocuments({ isAdmin, onPreviewDoc }) {
  const [docs, setDocs] = useState([]);
  const [packages, setPackages] = useState([]);
  const [jobs, setJobs] = useState({}); // version_id -> live job state from SSE
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [uploading, setUploading] = useState(false);
  const [historyDoc, setHistoryDoc] = useState(null);
  const [accessDoc, setAccessDoc] = useState(null);
  const fileInputRef = useRef(null);

  const [file, setFile] = useState(null);
  const [title, setTitle] = useState("");
  const [docType, setDocType] = useState("specification");
  const [pkg, setPkg] = useState("all");
  const [dateOfIssue, setDateOfIssue] = useState(today());
  const [effectiveDate, setEffectiveDate] = useState(today());
  const [amendsDocId, setAmendsDocId] = useState("");
  const [amendsClause, setAmendsClause] = useState("");

  const loadDocs = useCallback(async () => {
    try {
      const data = await apiFetch("/api/documents");
      setDocs(data.documents || []);
      setError("");
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDocs();
    apiFetch("/api/packages").then((d) => setPackages(d.packages || [])).catch(() => {});
  }, [loadDocs]);

  // Live progress over SSE (admin only). A finished job reloads the list.
  useEffect(() => {
    if (!isAdmin) return undefined;
    return subscribeIngestion({
      onSnapshot: (list) => setJobs(Object.fromEntries(list.map((j) => [j.version_id, j]))),
      onProgress: (ev) => {
        setJobs((prev) => ({ ...prev, [ev.version_id]: ev }));
        if (["succeeded", "failed", "queued"].includes(ev.status)) loadDocs();
      },
    });
  }, [isAdmin, loadDocs]);

  async function handleUpload(e) {
    e.preventDefault();
    if (!file || !title.trim()) return;
    setUploading(true);
    setError("");
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("title", title.trim());
      fd.append("doc_type", docType);
      fd.append("package", pkg);
      fd.append("date_of_issue", dateOfIssue);
      fd.append("effective_date", effectiveDate);
      if (docType === "circular" && amendsDocId) {
        fd.append("amends_doc_id", amendsDocId);
        fd.append("amends_clause", amendsClause.trim());
      }
      await apiFetch("/api/documents", { method: "POST", body: fd });
      setFile(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
      setTitle("");
      setAmendsClause("");
      await loadDocs();
    } catch (err) {
      setError(err.message);
    } finally {
      setUploading(false);
    }
  }

  function liveJob(d) {
    const j = jobs[d.latest_version_id];
    if (j && ["queued", "running"].includes(j.status)) return j;
    if (["queued", "processing"].includes(d.status) && d.job_status) {
      return { stage: d.job_stage, progress: d.job_progress };
    }
    return null;
  }

  const input = "w-full border border-slate-300 rounded px-2.5 py-1.5";

  return (
    <div className="flex-1 overflow-y-auto p-6 space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold text-slate-900">
            {isAdmin ? "Document Management & Indexing" : "Accessible Project Documents"}
          </h1>
          <p className="text-xs text-slate-500 mt-0.5">
            {isAdmin
              ? "Upload PDFs, attach circular amendments, upload corrected versions and roll back."
              : "Documents you can read, based on your packages and grants."}
          </p>
        </div>
        <button
          onClick={loadDocs}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-slate-300 bg-white hover:bg-slate-50 text-xs font-medium"
        >
          <RefreshCw className="w-3.5 h-3.5" /> Refresh
        </button>
      </div>

      {error && <div className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-700">{error}</div>}

      {isAdmin && (
        <form onSubmit={handleUpload} className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-3">
          <div className="text-sm font-semibold text-slate-800 flex items-center gap-2">
            <Upload className="w-4 h-4 text-amber-600" /> Upload New PDF Document
          </div>
          <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-3 text-xs">
            <div>
              <label className="block text-slate-600 mb-1">Document Title *</label>
              <input type="text" required value={title} onChange={(e) => setTitle(e.target.value)}
                placeholder="e.g. Circular 07 - Culvert Curing" className={input} />
            </div>
            <div>
              <label className="block text-slate-600 mb-1">Document Type</label>
              <select value={docType} onChange={(e) => setDocType(e.target.value)} className={`${input} bg-white`}>
                <option value="contract">Contract Conditions</option>
                <option value="specification">Technical Specification</option>
                <option value="quality_manual">Quality Manual</option>
                <option value="circular">Circular (Amendment)</option>
                <option value="mom">Minutes of Meeting (MoM)</option>
              </select>
            </div>
            <div>
              <label className="block text-slate-600 mb-1">Package Access</label>
              <select value={pkg} onChange={(e) => setPkg(e.target.value)} className={`${input} bg-white`}>
                <option value="all">All Packages</option>
                {packages.map((p) => (
                  <option key={p.code} value={p.code}>{p.code} only</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-slate-600 mb-1">Date of Issue</label>
              <input type="date" value={dateOfIssue} onChange={(e) => setDateOfIssue(e.target.value)} className={input} />
            </div>
            <div>
              <label className="block text-slate-600 mb-1">Effective Date</label>
              <input type="date" value={effectiveDate} onChange={(e) => setEffectiveDate(e.target.value)} className={input} />
            </div>
            <div>
              <label className="block text-slate-600 mb-1">PDF File *</label>
              <input ref={fileInputRef} type="file" accept=".pdf" required
                onChange={(e) => setFile(e.target.files?.[0] || null)} className="w-full text-xs" />
            </div>
            {docType === "circular" && (
              <>
                <div>
                  <label className="block text-slate-600 mb-1">Amends Document</label>
                  <select value={amendsDocId} onChange={(e) => setAmendsDocId(e.target.value)} className={`${input} bg-white`}>
                    <option value="">-- Select target document --</option>
                    {docs.filter((d) => d.doc_type !== "circular").map((d) => (
                      <option key={d.id} value={d.id}>{d.title}</option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-slate-600 mb-1">Amends Clause Number</label>
                  <input type="text" value={amendsClause} onChange={(e) => setAmendsClause(e.target.value)}
                    placeholder="e.g. 4.12.3" className={input} />
                </div>
              </>
            )}
          </div>
          <button type="submit" disabled={uploading}
            className="px-4 py-1.5 rounded-md bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium disabled:opacity-40">
            {uploading ? "Uploading..." : "Upload & Queue Indexing"}
          </button>
        </form>
      )}

      <div className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 uppercase text-[11px]">
              <tr>
                <th className="px-4 py-2.5">Document</th>
                <th className="px-3 py-2.5">Type</th>
                <th className="px-3 py-2.5">Package</th>
                <th className="px-3 py-2.5">Effective</th>
                <th className="px-3 py-2.5">Amends</th>
                <th className="px-3 py-2.5">Version / Pages</th>
                {isAdmin && <th className="px-3 py-2.5">Status</th>}
                <th className="px-4 py-2.5 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {loading ? (
                <tr><td colSpan={8} className="px-4 py-6 text-center text-slate-400">Loading documents...</td></tr>
              ) : (
                docs.map((d) => {
                  const job = isAdmin ? liveJob(d) : null;
                  const showStatus = job ? "processing" : d.status;
                  return (
                    <tr key={d.id} className="hover:bg-slate-50/70 align-top">
                      <td className="px-4 py-2.5 font-medium text-slate-900">
                        {d.title}
                        <div className="text-[11px] text-slate-400 font-normal">{d.filename || "—"}</div>
                      </td>
                      <td className="px-3 py-2.5 capitalize">{d.doc_type.replace("_", " ")}</td>
                      <td className="px-3 py-2.5">
                        <span className={`px-2 py-0.5 rounded font-medium ${
                          d.package === "all" ? "bg-slate-100 text-slate-700" : "bg-amber-100 text-amber-900"}`}>
                          {d.package}
                        </span>
                      </td>
                      <td className="px-3 py-2.5">{d.effective_date || "—"}</td>
                      <td className="px-3 py-2.5 text-slate-600">
                        {d.amendments?.length
                          ? d.amendments.map((a) => (
                              <div key={`${a.document_id}-${a.clause}`}>
                                {a.title} <span className="font-mono">({a.clause})</span>
                              </div>
                            ))
                          : "—"}
                      </td>
                      <td className="px-3 py-2.5">
                        {d.current_version_no ? `v${d.current_version_no}` : "none yet"}
                        {d.page_count ? ` · ${d.page_count}p (${d.chunk_count} chunks)` : ""}
                        {isAdmin && d.version_count > 1 && (
                          <div className="text-[10px] text-slate-400">{d.version_count} versions</div>
                        )}
                      </td>
                      {isAdmin && (
                        <td className="px-3 py-2.5">
                          <span className={`px-2 py-0.5 rounded-full font-medium capitalize ${STATUS_COLORS[showStatus] || "bg-slate-100"}`}>
                            {showStatus}
                          </span>
                          {d.latest_version_no && d.latest_version_no !== d.current_version_no && (
                            <span className="ml-1 text-[10px] text-slate-500">(v{d.latest_version_no})</span>
                          )}
                          <ProgressBar job={job} />
                          {!job && d.status === "failed" && d.latest_error && (
                            <div className="text-[10px] text-rose-600 mt-0.5 max-w-[200px]" title={d.latest_error}>
                              {d.latest_error}
                              {d.current_version_no ? ` — v${d.current_version_no} still answers` : ""}
                            </div>
                          )}
                        </td>
                      )}
                      <td className="px-4 py-2.5 text-right space-x-2 whitespace-nowrap">
                        {d.current_version_id && (
                          <button
                            onClick={() => onPreviewDoc({ doc_id: d.id, doc_title: d.title, page_number: 1, chunk_id: null, snippet: "" })}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-300 hover:bg-slate-100 text-slate-700"
                          >
                            <Eye className="w-3.5 h-3.5" /> View
                          </button>
                        )}
                        {isAdmin && (
                          <>
                            <button onClick={() => setHistoryDoc(d)}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded bg-amber-50 border border-amber-300 hover:bg-amber-100 text-amber-900">
                              <History className="w-3.5 h-3.5" /> Versions
                            </button>
                            <button onClick={() => setAccessDoc(d)}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-300 hover:bg-slate-100 text-slate-700">
                              <Shield className="w-3.5 h-3.5" /> Access
                            </button>
                          </>
                        )}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {historyDoc && (
        <VersionDrawer
          doc={historyDoc}
          jobs={jobs}
          onClose={() => setHistoryDoc(null)}
          onChanged={loadDocs}
          onPreview={onPreviewDoc}
        />
      )}
      {accessDoc && <AccessDrawer doc={accessDoc} packages={packages} onClose={() => setAccessDoc(null)} onChanged={loadDocs} />}
    </div>
  );
}
