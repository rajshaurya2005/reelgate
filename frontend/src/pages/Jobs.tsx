import { useMemo, useState } from "react";
import { formatClipRange } from "../lib/format";
import { cancelJob } from "../lib/ipc";
import type { AccountMeta, InternalJob, JobStatus } from "../types";

interface Props {
  jobs: InternalJob[];
  accounts: AccountMeta[];
  serverRunning: boolean;
  onRefresh: () => Promise<void>;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}

const ALL_STATUSES: JobStatus[] = [
  "queued",
  "downloading",
  "transcoding",
  "awaiting_approval",
  "scheduled",
  "uploading",
  "succeeded",
  "failed",
  "rejected",
  "cancelled",
];

const CANCELLABLE: Set<JobStatus> = new Set([
  "queued",
  "downloading",
  "transcoding",
  "awaiting_approval",
  "scheduled",
]);

export function Jobs({
  jobs,
  accounts,
  serverRunning,
  onRefresh,
  onError,
  onNotice,
}: Props) {
  const [accountFilter, setAccountFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [search, setSearch] = useState("");
  const [limit, setLimit] = useState(50);
  const [busyId, setBusyId] = useState<string | null>(null);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return jobs
      .filter((j) => (!accountFilter ? true : j.account_id === accountFilter))
      .filter((j) => (!statusFilter ? true : j.status === statusFilter))
      .filter((j) => {
        if (!q) return true;
        return (
          j.job_id.toLowerCase().includes(q) ||
          (j.title ?? "").toLowerCase().includes(q) ||
          j.video_id.toLowerCase().includes(q) ||
          j.caption.toLowerCase().includes(q)
        );
      })
      .slice(0, limit);
  }, [jobs, accountFilter, statusFilter, search, limit]);

  const handleCancel = async (job: InternalJob) => {
    setBusyId(job.job_id);
    try {
      await cancelJob(job.job_id);
      onNotice(`Cancelled ${job.job_id}.`);
      await onRefresh();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const accountHandle = (id: string) =>
    accounts.find((a) => a.account_id === id)?.handle ?? id;

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1>Jobs</h1>
          <p className="muted">Track download, transcode, approval, and Instagram upload progress.</p>
        </div>
        <button className="btn" onClick={onRefresh}>
          Refresh
        </button>
      </div>

      <div className="card filter-bar">
        <select value={accountFilter} onChange={(e) => setAccountFilter(e.target.value)}>
          <option value="">All Accounts</option>
          {accounts.map((a) => (
            <option key={a.account_id} value={a.account_id}>
              {a.handle} ({a.label})
            </option>
          ))}
        </select>

        <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
          <option value="">All Statuses</option>
          {ALL_STATUSES.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>

        <input
          placeholder="Search job ID, title, video ID..."
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />

        <select
          value={limit}
          onChange={(e) => setLimit(Number.parseInt(e.target.value, 10))}
        >
          <option value={20}>20 rows</option>
          <option value={50}>50 rows</option>
          <option value={100}>100 rows</option>
          <option value={200}>200 rows</option>
        </select>
      </div>

      <div className="card table-wrap">
        {filtered.length === 0 ? (
          <div className="empty-state">
            <p>No jobs match the current filters.</p>
          </div>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th>Job</th>
                <th>Account</th>
                <th>Video</th>
                <th>Status</th>
                <th>Progress</th>
                <th>Result / Error</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((job) => (
                <tr key={job.job_id}>
                  <td>
                    <code className="mono small">{job.job_id}</code>
                    <div className="muted tiny">
                      {new Date(job.created_at).toLocaleString()}
                    </div>
                  </td>
                  <td>{accountHandle(job.account_id)}</td>
                  <td>
                    <div className="truncate-cell" title={job.title ?? job.canonical_url}>
                      {job.title || job.video_id}
                    </div>
                    {formatClipRange(job.clip_start_sec, job.clip_end_sec) && (
                      <span className="tag mono tiny">
                        {formatClipRange(job.clip_start_sec, job.clip_end_sec)}
                      </span>
                    )}
                  </td>
                  <td>
                    <span className={`pill pill-${job.status}`}>{job.status}</span>
                    {job.status === "scheduled" && job.scheduled_for && (
                      <div className="muted tiny">
                        {new Date(job.scheduled_for).toLocaleString()}
                      </div>
                    )}
                  </td>
                  <td className="progress-cell">
                    <div className="progress-track">
                      <div
                        className="progress-fill"
                        style={{ width: `${Math.max(0, Math.min(100, job.progress_pct))}%` }}
                      />
                    </div>
                    <span className="tiny mono">{job.progress_pct}%</span>
                  </td>
                  <td>
                    {job.ig_permalink ? (
                      <a href={job.ig_permalink} target="_blank" rel="noreferrer">
                        View Reel ↗
                      </a>
                    ) : job.error_code ? (
                      <div className="error-text small">
                        <strong>{job.error_code}</strong>: {job.error_message}
                      </div>
                    ) : (
                      <span className="muted small">—</span>
                    )}
                  </td>
                  <td>
                    {CANCELLABLE.has(job.status) ? (
                      <button
                        className="btn btn-xs btn-danger-outline"
                        disabled={!serverRunning || busyId === job.job_id}
                        onClick={() => handleCancel(job)}
                      >
                        Cancel
                      </button>
                    ) : (
                      <span className="muted tiny">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
