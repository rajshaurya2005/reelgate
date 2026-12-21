import { useEffect, useState } from "react";
import {
  formatClipRange,
  fromDateTimeLocalValue,
  toDateTimeLocalValue,
} from "../lib/format";
import { approveJob, rejectJob, toPreviewUrl } from "../lib/ipc";
import type { AccountMeta, InternalJob } from "../types";

interface Props {
  jobs: InternalJob[];
  accounts: AccountMeta[];
  serverRunning: boolean;
  onRefresh: () => Promise<void>;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}

const CAPTION_MAX = 2200;

export function Approvals({
  jobs,
  accounts,
  serverRunning,
  onRefresh,
  onError,
  onNotice,
}: Props) {
  const pending = jobs.filter((j) => j.status === "awaiting_approval");
  const [captions, setCaptions] = useState<Record<string, string>>({});
  const [schedules, setSchedules] = useState<Record<string, string>>({});
  const [busyId, setBusyId] = useState<string | null>(null);

  useEffect(() => {
    setCaptions((prev) => {
      const next = { ...prev };
      for (const job of pending) {
        if (!(job.job_id in next)) {
          next[job.job_id] = job.caption;
        }
      }
      return next;
    });
    setSchedules((prev) => {
      const next = { ...prev };
      for (const job of pending) {
        if (!(job.job_id in next)) {
          next[job.job_id] = toDateTimeLocalValue(job.scheduled_for);
        }
      }
      return next;
    });
  }, [pending]);

  const accountLabel = (accountId: string) => {
    const acc = accounts.find((a) => a.account_id === accountId);
    return acc ? `${acc.handle} (${acc.label})` : accountId;
  };

  const handleApprove = async (job: InternalJob) => {
    const caption = (captions[job.job_id] ?? job.caption).trim();
    if (!caption || caption.length > CAPTION_MAX) {
      onError(`Caption must be between 1 and ${CAPTION_MAX} characters.`);
      return;
    }
    const localSched = schedules[job.job_id] ?? "";
    let scheduledForArg: string | undefined;
    if (localSched.trim()) {
      const iso = fromDateTimeLocalValue(localSched);
      if (!iso) {
        onError("Invalid schedule date/time.");
        return;
      }
      scheduledForArg = iso;
    } else if (job.scheduled_for) {
      scheduledForArg = "";
    }
    setBusyId(job.job_id);
    try {
      await approveJob(
        job.job_id,
        caption !== job.caption ? caption : undefined,
        scheduledForArg,
      );
      onNotice(
        scheduledForArg
          ? `Scheduled ${job.job_id} for ${new Date(scheduledForArg).toLocaleString()}.`
          : `Approved ${job.job_id} — upload started.`,
      );
      await onRefresh();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleReject = async (job: InternalJob) => {
    setBusyId(job.job_id);
    try {
      await rejectJob(job.job_id, "Rejected via dashboard");
      onNotice(`Rejected ${job.job_id}.`);
      await onRefresh();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1>Approvals Queue</h1>
          <p className="muted">
            Preview transcoded media and edit captions before uploading to Instagram.
          </p>
        </div>
        <span className="pill pill-awaiting_approval">
          {pending.length} pending
        </span>
      </div>

      {!serverRunning && pending.length > 0 && (
        <div className="banner banner-info">
          Start the server to approve or reject pending uploads.
        </div>
      )}

      {pending.length === 0 ? (
        <div className="card empty-state">
          <p>Queue is clear.</p>
          <span className="muted small">
            Jobs waiting for review will appear here automatically.
          </span>
        </div>
      ) : (
        <div className="approval-list">
          {pending.map((job) => {
            const videoSrc = toPreviewUrl(job.local_video_path);
            const coverSrc = toPreviewUrl(job.local_cover_path);
            const draft = captions[job.job_id] ?? job.caption;
            const hasAspectWarning =
              job.reframe_mode === "original" &&
              job.warnings.some((w) =>
                w.toLowerCase().includes("aspect") || w.toLowerCase().includes("landscape"),
              );
            const overLimit = draft.length > CAPTION_MAX;
            const busy = busyId === job.job_id;
            const clipRange = formatClipRange(job.clip_start_sec, job.clip_end_sec);
            const reframeLabel =
              job.reframe_mode === "center_crop"
                ? "9:16 Crop"
                : job.reframe_mode === "blur_pad"
                  ? "9:16 Blur Pad"
                  : null;

            return (
              <section className="card approval-card" key={job.job_id}>
                <div className="approval-media">
                  {videoSrc ? (
                    <video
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

                <div className="approval-body">
                  <div className="approval-header">
                    <div>
                      <strong>{job.title || job.video_id}</strong>
                      <div className="muted small">{accountLabel(job.account_id)}</div>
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
                      onChange={(e) =>
                        setCaptions((prev) => ({ ...prev, [job.job_id]: e.target.value }))
                      }
                    />
                  </label>

                  <label className="full-width">
                    <span className="small muted">Schedule for (optional)</span>
                    <input
                      type="datetime-local"
                      value={schedules[job.job_id] ?? ""}
                      onChange={(e) =>
                        setSchedules((prev) => ({ ...prev, [job.job_id]: e.target.value }))
                      }
                    />
                  </label>

                  <div className="button-row">
                    <button
                      className="btn btn-primary"
                      disabled={!serverRunning || busy || overLimit || draft.trim().length === 0}
                      onClick={() => handleApprove(job)}
                    >
                      {(schedules[job.job_id] ?? "").trim()
                        ? "Approve & Schedule"
                        : "Approve & Upload"}
                    </button>
                    <button
                      className="btn btn-danger-outline"
                      disabled={!serverRunning || busy}
                      onClick={() => handleReject(job)}
                    >
                      Reject
                    </button>
                  </div>
                </div>
              </section>
            );
          })}
        </div>
      )}
    </div>
  );
}
