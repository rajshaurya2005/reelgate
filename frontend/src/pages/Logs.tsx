import { useMemo, useState } from "react";
import { checkYtDlpUpdate, exportDiagnostics, updateYtDlp } from "../lib/ipc";
import type { LogLine, ServerStatus, YtDlpUpdateCheck } from "../types";

interface Props {
  logs: LogLine[];
  status: ServerStatus;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}

export function Logs({ logs, status, onError, onNotice }: Props) {
  const [levelFilter, setLevelFilter] = useState("ALL");
  const [updateInfo, setUpdateInfo] = useState<YtDlpUpdateCheck | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const filteredLogs = useMemo(() => {
    if (levelFilter === "ALL") return logs;
    return logs.filter((l) => l.level.toUpperCase() === levelFilter);
  }, [logs, levelFilter]);

  const handleCheckUpdate = async () => {
    setBusy("check");
    try {
      const info = await checkYtDlpUpdate();
      setUpdateInfo(info);
      onNotice(
        info.update_available
          ? `yt-dlp update available: ${info.latest_version}`
          : `yt-dlp is up to date (${info.current_version ?? info.latest_version ?? "unknown"}).`,
      );
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const handleUpdateYtDlp = async () => {
    setBusy("update");
    try {
      const res = await updateYtDlp();
      setUpdateInfo({
        current_version: res.version,
        latest_version: res.version,
        update_available: false,
      });
      onNotice(`Updated yt-dlp to ${res.version} (SHA-256 verified).`);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const handleExport = async () => {
    setBusy("export");
    try {
      const res = await exportDiagnostics();
      onNotice(`Redacted diagnostics exported to ${res.path}`);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1>Logs &amp; Binaries</h1>
          <p className="muted">
            Secrets, tokens, cookies, and session payloads are automatically redacted.
          </p>
        </div>
        <div className="button-row compact">
          <button
            className="btn"
            disabled={busy !== null}
            onClick={handleExport}
          >
            Export Diagnostics (Redacted)
          </button>
        </div>
      </div>

      <section className="card">
        <div className="card-title">Binary Versions</div>
        <div className="stats-row">
          <div className="stat">
            <span className="stat-label">yt-dlp</span>
            <span className="stat-value mono">
              {updateInfo?.current_version ?? status.ytdlp_version ?? "—"}
            </span>
          </div>
          <div className="stat">
            <span className="stat-label">ffmpeg</span>
            <span className="stat-value mono">{status.ffmpeg_version ?? "—"}</span>
          </div>
          <div className="stat">
            <span className="stat-label">Sidecar</span>
            <span className="stat-value mono">{status.version ?? "—"}</span>
          </div>
          <div className="stat">
            <span className="stat-label">Latest yt-dlp</span>
            <span className="stat-value mono">{updateInfo?.latest_version ?? "—"}</span>
          </div>
        </div>

        <div className="button-row">
          <button className="btn" disabled={busy !== null} onClick={handleCheckUpdate}>
            Check yt-dlp Update
          </button>
          <button
            className="btn btn-primary"
            disabled={busy !== null}
            onClick={handleUpdateYtDlp}
          >
            {busy === "update" ? "Downloading & Verifying..." : "Update yt-dlp"}
          </button>
        </div>
      </section>

      <section className="card">
        <div className="logs-toolbar">
          <div className="card-title">Live Event Log ({filteredLogs.length})</div>
          <select value={levelFilter} onChange={(e) => setLevelFilter(e.target.value)}>
            <option value="ALL">All Levels</option>
            <option value="DEBUG">DEBUG</option>
            <option value="INFO">INFO</option>
            <option value="WARNING">WARNING</option>
            <option value="ERROR">ERROR</option>
          </select>
        </div>

        <div className="log-viewer">
          {filteredLogs.length === 0 ? (
            <div className="muted small">No log entries matching filter.</div>
          ) : (
            filteredLogs
              .slice()
              .reverse()
              .map((line, i) => (
                <div className={`log-line log-${line.level.toLowerCase()}`} key={`${line.ts}-${i}`}>
                  <span className="log-ts">{line.ts}</span>
                  <span className="log-lvl">{line.level}</span>
                  <span className="log-src">{line.logger}</span>
                  <span className="log-msg">{line.message}</span>
                </div>
              ))
          )}
        </div>
      </section>
    </div>
  );
}
