import React, { useEffect, useRef, useState } from "react";
import { Eye, RefreshCw, Upload } from "lucide-react";
import { apiFetch } from "../api";

const STATUS_COLORS = {
  queued: "bg-slate-100 text-slate-700",
  processing: "bg-blue-100 text-blue-700",
  ready: "bg-emerald-100 text-emerald-800",
  failed: "bg-rose-100 text-rose-800",
};

export default function AdminDocuments({ username, isAdmin, onPreviewDoc }) {
  const [docs, setDocs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef(null);

  // Upload form fields
  const [file, setFile] = useState(null);
  const [title, setTitle] = useState("");
  const [docType, setDocType] = useState("specification");
  const [pkg, setPkg] = useState("all");
  const [dateOfIssue, setDateOfIssue] = useState(new Date().toISOString().slice(0, 10));
  const [effectiveDate, setEffectiveDate] = useState(new Date().toISOString().slice(0, 10));
  const [amendsDocId, setAmendsDocId] = useState("");
  const [amendsClause, setAmendsClause] = useState("");

  async function loadDocs() {
    try {
      const data = await apiFetch("/api/documents", { username });
      setDocs(data.documents || []);
      setError("");
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadDocs();
  }, [username]);

  // Poll while any document is queued or processing
  useEffect(() => {
    const busy = docs.some((d) => d.status === "queued" || d.status === "processing");
    if (!busy) return;
    const t = setInterval(loadDocs, 1500);
    return () => clearInterval(t);
  }, [docs, username]);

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
      await apiFetch("/api/documents", { username, method: "POST", body: fd });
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

  async function handleReplace(docId, inputEl) {
    const selectedFile = inputEl.files?.[0];
    inputEl.value = "";
    if (!selectedFile) return;
    try {
      const fd = new FormData();
      fd.append("file", selectedFile);
      await apiFetch(`/api/documents/${docId}/replace`, {
        username,
        method: "POST",
        body: fd,
      });
      await loadDocs();
    } catch (err) {
      alert(err.message);
    }
  }

  return (
    <div className="flex-1 overflow-y-auto p-6 space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold text-slate-900">
            {isAdmin ? "Document Management & Indexing" : "Accessible Project Documents"}
          </h1>
          <p className="text-xs text-slate-500 mt-0.5">
            {isAdmin
              ? "Upload PDFs, attach circular amendments, or replace corrected versions."
              : "Documents filtered by your assigned package permissions."}
          </p>
        </div>
        <button
          onClick={loadDocs}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-slate-300 bg-white hover:bg-slate-50 text-xs font-medium"
        >
          <RefreshCw className="w-3.5 h-3.5" /> Refresh
        </button>
      </div>

      {error && (
        <div className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-700">{error}</div>
      )}

      {/* Upload Form (Admin only) */}
      {isAdmin && (
        <form
          onSubmit={handleUpload}
          className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-3"
        >
          <div className="text-sm font-semibold text-slate-800 flex items-center gap-2">
            <Upload className="w-4 h-4 text-amber-600" /> Upload New PDF Document
          </div>

          <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-3 text-xs">
            <div>
              <label className="block text-slate-600 mb-1">Document Title *</label>
              <input
                type="text"
                required
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="e.g. Circular 07 - Culvert Curing"
                className="w-full border border-slate-300 rounded px-2.5 py-1.5"
              />
            </div>

            <div>
              <label className="block text-slate-600 mb-1">Document Type</label>
              <select
                value={docType}
                onChange={(e) => setDocType(e.target.value)}
                className="w-full border border-slate-300 rounded px-2.5 py-1.5 bg-white"
              >
                <option value="contract">Contract Conditions</option>
                <option value="specification">Technical Specification</option>
                <option value="quality_manual">Quality Manual</option>
                <option value="circular">Circular (Amendment)</option>
                <option value="mom">Minutes of Meeting (MoM)</option>
              </select>
            </div>

            <div>
              <label className="block text-slate-600 mb-1">Package Access</label>
              <select
                value={pkg}
                onChange={(e) => setPkg(e.target.value)}
                className="w-full border border-slate-300 rounded px-2.5 py-1.5 bg-white"
              >
                <option value="all">All Packages</option>
                <option value="PKG-1">PKG-1 Only</option>
                <option value="PKG-2">PKG-2 Only</option>
                <option value="PKG-3">PKG-3 Only</option>
              </select>
            </div>

            <div>
              <label className="block text-slate-600 mb-1">Date of Issue</label>
              <input
                type="date"
                value={dateOfIssue}
                onChange={(e) => setDateOfIssue(e.target.value)}
                className="w-full border border-slate-300 rounded px-2.5 py-1.5"
              />
            </div>

            <div>
              <label className="block text-slate-600 mb-1">Effective Date</label>
              <input
                type="date"
                value={effectiveDate}
                onChange={(e) => setEffectiveDate(e.target.value)}
                className="w-full border border-slate-300 rounded px-2.5 py-1.5"
              />
            </div>

            <div>
              <label className="block text-slate-600 mb-1">PDF File *</label>
              <input
                ref={fileInputRef}
                type="file"
                accept=".pdf"
                required
                onChange={(e) => setFile(e.target.files?.[0] || null)}
                className="w-full text-xs"
              />
            </div>

            {docType === "circular" && (
              <>
                <div>
                  <label className="block text-slate-600 mb-1">Amends Document</label>
                  <select
                    value={amendsDocId}
                    onChange={(e) => setAmendsDocId(e.target.value)}
                    className="w-full border border-slate-300 rounded px-2.5 py-1.5 bg-white"
                  >
                    <option value="">-- Select target document --</option>
                    {docs
                      .filter((d) => d.doc_type !== "circular")
                      .map((d) => (
                        <option key={d.id} value={d.id}>
                          {d.title}
                        </option>
                      ))}
                  </select>
                </div>
                <div>
                  <label className="block text-slate-600 mb-1">Amends Clause Number</label>
                  <input
                    type="text"
                    value={amendsClause}
                    onChange={(e) => setAmendsClause(e.target.value)}
                    placeholder="e.g. 4.12.3"
                    className="w-full border border-slate-300 rounded px-2.5 py-1.5"
                  />
                </div>
              </>
            )}
          </div>

          <button
            type="submit"
            disabled={uploading}
            className="px-4 py-1.5 rounded-md bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium disabled:opacity-40"
          >
            {uploading ? "Uploading..." : "Upload & Queue Indexing"}
          </button>
        </form>
      )}

      {/* Documents Table */}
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
                <th className="px-3 py-2.5">Ver / Pages</th>
                <th className="px-3 py-2.5">Status</th>
                <th className="px-4 py-2.5 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {loading ? (
                <tr>
                  <td colSpan={8} className="px-4 py-6 text-center text-slate-400">
                    Loading documents...
                  </td>
                </tr>
              ) : (
                docs.map((d) => (
                  <tr key={d.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-2.5 font-medium text-slate-900">
                      {d.title}
                      <div className="text-[11px] text-slate-400 font-normal">{d.filename}</div>
                    </td>
                    <td className="px-3 py-2.5 capitalize">{d.doc_type.replace("_", " ")}</td>
                    <td className="px-3 py-2.5">
                      <span
                        className={`px-2 py-0.5 rounded font-medium ${
                          d.package === "all"
                            ? "bg-slate-100 text-slate-700"
                            : "bg-amber-100 text-amber-900"
                        }`}
                      >
                        {d.package}
                      </span>
                    </td>
                    <td className="px-3 py-2.5">{d.effective_date}</td>
                    <td className="px-3 py-2.5 text-slate-600">
                      {d.amends_clause ? (
                        <span>
                          {d.amends_doc_title} <span className="font-mono">({d.amends_clause})</span>
                        </span>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="px-3 py-2.5">
                      v{d.version} · {d.page_count}p ({d.chunk_count} chunks)
                    </td>
                    <td className="px-3 py-2.5">
                      <span
                        className={`px-2 py-0.5 rounded-full font-medium capitalize ${
                          STATUS_COLORS[d.status] || "bg-slate-100"
                        }`}
                        title={d.error_reason || ""}
                      >
                        {d.status}
                      </span>
                      {d.error_reason && (
                        <div className="text-[10px] text-rose-600 mt-0.5 max-w-[180px] truncate">
                          {d.error_reason}
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-2.5 text-right space-x-2 whitespace-nowrap">
                      <button
                        onClick={() =>
                          onPreviewDoc({
                            doc_id: d.id,
                            doc_title: d.title,
                            page_number: 1,
                            chunk_id: null,
                            snippet: "",
                          })
                        }
                        className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-300 hover:bg-slate-100 text-slate-700"
                      >
                        <Eye className="w-3.5 h-3.5" /> View
                      </button>

                      {isAdmin && (
                        <label className="inline-flex items-center gap-1 px-2 py-1 rounded bg-amber-50 border border-amber-300 hover:bg-amber-100 text-amber-900 cursor-pointer">
                          Replace
                          <input
                            type="file"
                            accept=".pdf"
                            className="hidden"
                            onChange={(e) => handleReplace(d.id, e.target)}
                          />
                        </label>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
