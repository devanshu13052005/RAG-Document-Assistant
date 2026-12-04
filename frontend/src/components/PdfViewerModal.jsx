import React, { useEffect, useState } from "react";
import { ChevronLeft, ChevronRight, ExternalLink, X } from "lucide-react";
import { fetchPageImageUrl, openRawPdf } from "../api";

export default function PdfViewerModal({ citation, onClose }) {
  const [page, setPage] = useState(citation?.page_number || 1);
  const [totalPages, setTotalPages] = useState(null);
  const [imgUrl, setImgUrl] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    setPage(citation?.page_number || 1);
    setTotalPages(null);
  }, [citation]);

  useEffect(() => {
    if (!citation) return;
    let active = true;
    let objectUrl = null;
    setLoading(true);
    setError("");

    // Only highlight on the originally cited page
    const chunkId = page === citation.page_number ? citation.chunk_id : null;

    fetchPageImageUrl({
      docId: citation.doc_id,
      pageNumber: page,
      chunkId,
      versionId: citation.version_id,
    })
      .then(({ url, totalPages: tp }) => {
        if (!active) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrl = url;
        setImgUrl(url);
        if (tp) setTotalPages(tp);
      })
      .catch((err) => {
        if (active) setError(err.message);
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [citation, page]);

  if (!citation) return null;

  return (
    <div className="fixed inset-0 z-50 bg-slate-950/70 flex items-center justify-center p-4">
      <div className="bg-white rounded-xl shadow-2xl w-full max-w-5xl max-h-[92vh] flex flex-col overflow-hidden">
        {/* Header */}
        <div className="px-4 py-3 border-b border-slate-200 flex items-center justify-between bg-slate-50">
          <div>
            <h3 className="font-semibold text-slate-900 text-sm">{citation.doc_title}</h3>
            <p className="text-xs text-slate-500">
              Page {page}
              {totalPages ? ` of ${totalPages}` : ""}
              {page === citation.page_number && citation.chunk_id ? " — Cited passage highlighted" : ""}
              {citation.version_label ? ` — ${citation.version_label}` : ""}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              disabled={page <= 1}
              className="p-1.5 rounded border border-slate-300 hover:bg-slate-100 disabled:opacity-40"
              title="Previous page"
            >
              <ChevronLeft className="w-4 h-4" />
            </button>
            <span className="text-xs font-medium px-2">p. {page}</span>
            <button
              onClick={() => setPage((p) => (totalPages ? Math.min(totalPages, p + 1) : p + 1))}
              disabled={Boolean(totalPages && page >= totalPages)}
              className="p-1.5 rounded border border-slate-300 hover:bg-slate-100 disabled:opacity-40"
              title="Next page"
            >
              <ChevronRight className="w-4 h-4" />
            </button>
            <button
              onClick={() => openRawPdf({ docId: citation.doc_id, versionId: citation.version_id }).catch((e) => alert(e.message))}
              className="flex items-center gap-1 text-xs px-2.5 py-1.5 rounded border border-slate-300 hover:bg-slate-100 text-slate-700"
            >
              <ExternalLink className="w-3.5 h-3.5" /> Raw PDF
            </button>
            <button onClick={onClose} className="p-1.5 rounded hover:bg-slate-200 text-slate-600">
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-auto bg-slate-200/70 p-4 flex flex-col lg:flex-row gap-4">
          <div className="flex-1 flex justify-center items-start">
            {loading && <div className="text-sm text-slate-600 py-16">Rendering PDF page...</div>}
            {error && <div className="text-sm text-red-600 py-16">{error}</div>}
            {!loading && !error && imgUrl && (
              <img
                src={imgUrl}
                alt={`${citation.doc_title} page ${page}`}
                className="max-w-full rounded shadow-md bg-white border border-slate-300"
              />
            )}
          </div>

          {citation.snippet && (
            <div className="lg:w-72 shrink-0 bg-white rounded-lg border border-slate-200 p-3 self-start">
              <div className="text-xs font-semibold uppercase tracking-wide text-amber-700 mb-1.5">
                Cited Passage
              </div>
              {citation.heading_path && (
                <p className="text-[11px] text-slate-500 mb-1">{citation.heading_path}</p>
              )}
              <p className="text-xs text-slate-700 whitespace-pre-wrap leading-relaxed">{citation.snippet}</p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
