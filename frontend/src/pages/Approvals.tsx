import { useEffect, useState } from "react";
import { ApprovalCard } from "../components/approvals/ApprovalCard";
import { fromDateTimeLocalValue, toDateTimeLocalValue } from "../lib/format";
import { approveJob, rejectJob, updateJobCover } from "../lib/ipc";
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
  const [coverBusyId, setCoverBusyId] = useState<string | null>(null);
  const [coverRevisions, setCoverRevisions] = useState<Record<string, number>>({});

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

  const handleUpdateCover = async (job: InternalJob, timestampSec: number) => {
    setCoverBusyId(job.job_id);
    try {
      const updated = await updateJobCover(job.job_id, timestampSec);
      setCoverRevisions((prev) => ({
        ...prev,
        [job.job_id]: (prev[job.job_id] ?? 0) + 1,
      }));
      const shown = updated.cover_timestamp_sec ?? timestampSec;
      onNotice(`Updated cover frame for ${job.job_id} to ${shown.toFixed(2)}s.`);
      await onRefresh();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setCoverBusyId(null);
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
          {pending.map((job) => (
            <ApprovalCard
              key={job.job_id}
              job={job}
              accountLabel={accountLabel(job.account_id)}
              draft={captions[job.job_id] ?? job.caption}
              schedule={schedules[job.job_id] ?? ""}
              serverRunning={serverRunning}
              busy={busyId === job.job_id}
              coverBusy={coverBusyId === job.job_id}
              coverRevision={coverRevisions[job.job_id] ?? 0}
              onDraftChange={(value) =>
                setCaptions((prev) => ({ ...prev, [job.job_id]: value }))
              }
              onScheduleChange={(value) =>
                setSchedules((prev) => ({ ...prev, [job.job_id]: value }))
              }
              onApprove={() => handleApprove(job)}
              onReject={() => handleReject(job)}
              onUpdateCover={(ts) => handleUpdateCover(job, ts)}
            />
          ))}
        </div>
      )}
    </div>
  );
}
