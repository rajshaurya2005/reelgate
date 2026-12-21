import { formatUptime } from "../../lib/format";
import type { ServerStatus } from "../../types";

interface Props {
  status: ServerStatus;
  busy: boolean;
  isRunning: boolean;
  isTransitioning: boolean;
  onStart: () => void;
  onStop: () => void;
  onRestart: () => void;
}

export function ServerLifecycleCard({
  status,
  busy,
  isRunning,
  isTransitioning,
  onStart,
  onStop,
  onRestart,
}: Props) {
  return (
    <section className="card">
      <div className="card-title">Server Lifecycle</div>
      <div className="stats-row">
        <div className="stat">
          <span className="stat-label">Endpoint</span>
          <span className="stat-value mono">
            http://127.0.0.1:{status.mcp_port}/mcp
          </span>
        </div>
        <div className="stat">
          <span className="stat-label">Uptime</span>
          <span className="stat-value">{formatUptime(status.uptime_sec)}</span>
        </div>
        <div className="stat">
          <span className="stat-label">Active Jobs</span>
          <span className="stat-value">{status.active_jobs}</span>
        </div>
        <div className="stat">
          <span className="stat-label">Sidecar Version</span>
          <span className="stat-value mono">{status.version ?? "—"}</span>
        </div>
      </div>

      <div className="button-row">
        <button
          className="btn btn-primary"
          disabled={busy || isRunning || isTransitioning}
          onClick={onStart}
        >
          Start Server
        </button>
        <button
          className="btn"
          disabled={busy || !isRunning}
          onClick={onStop}
        >
          Stop
        </button>
        <button
          className="btn"
          disabled={busy || isTransitioning}
          onClick={onRestart}
        >
          Restart
        </button>
      </div>
    </section>
  );
}
