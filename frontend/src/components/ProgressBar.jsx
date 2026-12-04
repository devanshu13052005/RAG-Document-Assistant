import React from "react";

const STAGE_LABELS = {
  queued: "Queued",
  validating: "Validating",
  extracting: "Extracting text",
  ocr: "Running OCR",
  chunking: "Chunking",
  embedding: "Embedding",
  indexing: "Indexing",
  activating: "Activating",
  done: "Done",
};

export default function ProgressBar({ job }) {
  if (!job) return null;
  return (
    <div className="mt-1 w-40">
      <div className="h-1.5 rounded bg-slate-200 overflow-hidden">
        <div className="h-full bg-blue-500 transition-all" style={{ width: `${job.progress || 0}%` }} />
      </div>
      <div className="text-[10px] text-slate-500 mt-0.5">
        {STAGE_LABELS[job.stage] || job.stage} · {job.progress || 0}%
      </div>
    </div>
  );
}
