import { useRef } from "react";
import { formatClipRange, formatTimestamp } from "../../lib/format";
import { toPreviewUrl } from "../../lib/ipc";
import type { InternalJob } from "../../types";

const CAPTION_MAX = 2200;

interface Props {
  job: InternalJob;
  accountLabel: string;
  draft: string;
  schedule: string;
  serverRunning: boolean;
  busy: boolean;
  coverBusy: boolean;
  coverRevision: number;
  onDraftChange: (value: string) => void;
  onScheduleChange: (value: string) => void;
  onApprove: () => void;
  onReject: () => void;
  onUpdateCover: (timestampSec: number) => void;
}

export function ApprovalCard({
  job,
  accountLabel,
  draft,
  schedule,
  serverRunning,
  busy,
  coverBusy,
  coverRevision,
  onDraftChange,
  onScheduleChange,
  onApprove,
  onReject,
  onUpdateCover,
}: Props) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const videoSrc = toPreviewUrl(job.local_video_path);
  const rawCoverSrc = toPreviewUrl(job.local_cover_path);
  const cacheToken =
    coverRevision > 0
      ? `v=${encodeURIComponent(job.updated_at)}&r=${coverRevision}`
      : `v=${encodeURIComponent(job.updated_at)}`;
  const coverSrc = rawCoverSrc
    ? `${rawCoverSrc}${rawCoverSrc.includes("?") ? "&" : "?"}${cacheToken}`
    : null;
  const hasAspectWarning =
    job.reframe_mode === "original" &&
    job.warnings.some(
      (w) =>
        w.toLowerCase().includes("aspect") ||
        w.toLowerCase().includes("landscape"),
    );
  const overLimit = draft.length > CAPTION_MAX;
  const clipRange = formatClipRange(job.clip_start_sec, job.clip_end_sec);
  const reframeLabel =
    job.reframe_mode === "center_crop"
      ? "9:16 Crop"
      : job.reframe_mode === "blur_pad"
        ? "9:16 Blur Pad"
        : null;

  const handleUseCurrentFrame = () => {
    const rawTs = videoRef.current?.currentTime ?? 0;
    const safeTs = Number.isFinite(rawTs) && rawTs >= 0 ? rawTs : 0;
    onUpdateCover(Number(safeTs.toFixed(2)));
  };

  return (
    <section className="card approval-card">
      <div className="approval-media-col">
        <div className="approval-media">
          {videoSrc ? (
            <video
              ref={videoRef}
              src={videoSrc}
              poster={coverSrc ?? undefined}
              controls
              preload="metadata"
              className="preview-video"
            />
          ) : (
            <div className="preview-placeholder">
              <span>Video preview available inside Tauri desktop app</span>
              {job.title && <small className="muted">{job.title}</small>}
            </div>
          )}
        </div>

        <button
          type="button"
          className="btn btn-sm cover-picker-btn"
          disabled={!serverRunning || !videoSrc || busy || coverBusy}
          onClick={handleUseCurrentFrame}
        >
          {coverBusy ? "Updating cover..." : "Use Current Frame as Cover"}
        </button>

        <div className="cover-preview-row">
          {coverSrc ? (
            <img
              key={coverSrc}
              src={coverSrc}
              alt="Selected cover frame"
              className="cover-thumb"
            />
          ) : (
            <div className="cover-thumb cover-thumb-empty">No cover</div>
          )}
          <div className="cover-preview-meta">
            <span className="small muted">Cover frame</span>
            <code className="mono small">
              {formatTimestamp(job.cover_timestamp_sec)}
            </code>
          </div>
        </div>
      </div>

      <div className="approval-body">
        <div className="approval-header">
          <div>
            <strong>{job.title || job.video_id}</strong>
            <div className="muted small">{accountLabel}</div>
            {(clipRange || reframeLabel) && (
              <div className="tag-row">
                {clipRange && <span className="tag mono">{clipRange}</span>}
                {reframeLabel && <span className="tag">{reframeLabel}</span>}
              </div>
            )}
          </div>
          <code className="mono small">{job.job_id}</code>
        </div>

        {hasAspectWarning && (
          <div className="banner banner-warning">
            Landscape / non-9:16 video detected. It will upload as-is with warning.
          </div>
        )}

        {job.warnings.length > 0 && (
          <div className="tag-row">
            {job.warnings.map((w, i) => (
              <span className="tag tag-warning" key={`${job.job_id}-w-${i}`}>
                {w}
              </span>
            ))}
          </div>
        )}

        <label className="full-width">
          <div className="label-row">
            <span>Caption</span>
            <span className={`small mono ${overLimit ? "error-text" : "muted"}`}>
              {draft.length} / {CAPTION_MAX}
            </span>
          </div>
          <textarea
            rows={5}
            value={draft}
            onChange={(e) => onDraftChange(e.target.value)}
          />
        </label>

        <label className="full-width">
          <span className="small muted">Schedule for (optional)</span>
          <input
            type="datetime-local"
            value={schedule}
            onChange={(e) => onScheduleChange(e.target.value)}
          />
        </label>

        <div className="button-row">
          <button
            className="btn btn-primary"
            disabled={
              !serverRunning || busy || coverBusy || overLimit || draft.trim().length === 0
            }
            onClick={onApprove}
          >
            {schedule.trim() ? "Approve & Schedule" : "Approve & Upload"}
          </button>
          <button
            className="btn btn-danger-outline"
            disabled={!serverRunning || busy || coverBusy}
            onClick={onReject}
          >
            Reject
          </button>
        </div>
      </div>
    </section>
  );
}
