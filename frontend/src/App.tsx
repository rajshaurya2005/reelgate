import { useCallback, useEffect, useState } from "react";
import {
  getMcpConnectionInfo,
  getRecentLogs,
  isTauriRuntime,
  listAccounts,
  listJobs,
  onApprovalCreated,
  onChallengeRequired,
  onJobUpdated,
  onLogLine,
  onSidecarStatus,
  serverStatus,
} from "./lib/ipc";
import { Accounts } from "./pages/Accounts";
import { Approvals } from "./pages/Approvals";
import { Jobs } from "./pages/Jobs";
import { Logs } from "./pages/Logs";
import { Overview } from "./pages/Overview";
import type {
  AccountMeta,
  ChallengeRequiredEvent,
  InternalJob,
  LogLine,
  McpConnectionInfo,
  ServerStatus,
  TabId,
} from "./types";

const NAV_ITEMS: { id: TabId; label: string }[] = [
  { id: "overview", label: "Overview & MCP" },
  { id: "accounts", label: "Accounts" },
  { id: "approvals", label: "Approvals" },
  { id: "jobs", label: "Jobs" },
  { id: "logs", label: "Logs & Binaries" },
];

const INITIAL_STATUS: ServerStatus = {
  state: "stopped",
  mcp_port: 38471,
  uptime_sec: null,
  version: null,
  ytdlp_version: null,
  ffmpeg_version: null,
  active_jobs: 0,
  last_error: null,
};

export default function App() {
  const [tab, setTab] = useState<TabId>("overview");
  const [status, setStatus] = useState<ServerStatus>(INITIAL_STATUS);
  const [connection, setConnection] = useState<McpConnectionInfo | null>(null);
  const [accounts, setAccounts] = useState<AccountMeta[]>([]);
  const [jobs, setJobs] = useState<InternalJob[]>([]);
  const [logs, setLogs] = useState<LogLine[]>([]);
  const [challenges, setChallenges] = useState<Record<string, ChallengeRequiredEvent>>({});
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [bannerNotice, setBannerNotice] = useState<string | null>(null);

  const refreshData = useCallback(async () => {
    try {
      const [accs, page] = await Promise.all([
        listAccounts(),
        listJobs({ limit: 200, offset: 0 }),
      ]);
      setAccounts(accs);
      setJobs(page.jobs);
    } catch (e) {
      setBannerError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  const refreshConnection = useCallback(async () => {
    try {
      const info = await getMcpConnectionInfo();
      setConnection(info);
    } catch (e) {
      setBannerError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    (async () => {
      try {
        const [st, info, recent] = await Promise.all([
          serverStatus(),
          getMcpConnectionInfo(),
          getRecentLogs(),
        ]);
        setStatus(st);
        setConnection(info);
        setLogs(recent);
        await refreshData();
      } catch (e) {
        setBannerError(e instanceof Error ? e.message : String(e));
      }
    })();
  }, [refreshData]);

  useEffect(() => {
    const cleanups: Array<() => void> = [];
    let cancelled = false;

    const attach = async () => {
      const u1 = await onSidecarStatus((next) => {
        setStatus(next);
        refreshConnection();
        refreshData();
      });
      const u2 = await onJobUpdated(({ job }) => {
        setJobs((prev) => {
          const idx = prev.findIndex((j) => j.job_id === job.job_id);
          if (idx === -1) return [job, ...prev];
          const copy = prev.slice();
          copy[idx] = job;
          return copy;
        });
      });
      const u3 = await onApprovalCreated(() => {
        refreshData();
      });
      const u4 = await onChallengeRequired((ev) => {
        setChallenges((prev) => ({ ...prev, [ev.account_id]: ev }));
        refreshData();
      });
      const u5 = await onLogLine((line) => {
        setLogs((prev) => {
          const next = [...prev, line];
          return next.length > 500 ? next.slice(next.length - 500) : next;
        });
      });
      if (cancelled) {
        u1();
        u2();
        u3();
        u4();
        u5();
      } else {
        cleanups.push(u1, u2, u3, u4, u5);
      }
    };

    attach();
    return () => {
      cancelled = true;
      cleanups.forEach((fn) => fn());
    };
  }, [refreshConnection, refreshData]);

  useEffect(() => {
    if (!bannerNotice) return;
    const t = setTimeout(() => setBannerNotice(null), 4000);
    return () => clearTimeout(t);
  }, [bannerNotice]);

  const pendingApprovalsCount = jobs.filter((j) => j.status === "awaiting_approval").length;
  const serverRunning = status.state === "running";

  const showError = (msg: string) => {
    setBannerNotice(null);
    setBannerError(msg);
  };

  const showNotice = (msg: string) => {
    setBannerError(null);
    setBannerNotice(msg);
  };

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-dot" />
          <div>
            <div className="brand-name">Insta-Agent</div>
            <div className="brand-sub">MCP Desktop Host</div>
          </div>
        </div>

        <nav className="nav">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              className={`nav-item ${tab === item.id ? "active" : ""}`}
              onClick={() => setTab(item.id)}
            >
              <span>{item.label}</span>
              {item.id === "approvals" && pendingApprovalsCount > 0 && (
                <span className="nav-badge">{pendingApprovalsCount}</span>
              )}
            </button>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div className="sidebar-status">
            <span className={`dot dot-${status.state}`} />
            <span>{status.state}</span>
            <span className="mono muted">:{status.mcp_port}</span>
          </div>
          {!isTauriRuntime() && (
            <div className="preview-chip">Browser Preview</div>
          )}
        </div>
      </aside>

      <main className="main-content">
        {bannerError && (
          <div className="toast toast-error">
            <span>{bannerError}</span>
            <button className="toast-close" onClick={() => setBannerError(null)}>
              ×
            </button>
          </div>
        )}
        {bannerNotice && (
          <div className="toast toast-notice">
            <span>{bannerNotice}</span>
            <button className="toast-close" onClick={() => setBannerNotice(null)}>
              ×
            </button>
          </div>
        )}

        {tab === "overview" && (
          <Overview
            status={status}
            connection={connection}
            onStatusChange={(next) => {
              setStatus(next);
              refreshConnection();
              refreshData();
            }}
            onConnectionChange={(next) => {
              setConnection(next);
              showNotice("MCP Bearer token rotated.");
            }}
            onError={showError}
          />
        )}
        {tab === "accounts" && (
          <Accounts
            accounts={accounts}
            serverRunning={serverRunning}
            pendingChallenges={challenges}
            onRefresh={refreshData}
            onChallengeResolved={(id) =>
              setChallenges((prev) => {
                const next = { ...prev };
                delete next[id];
                return next;
              })
            }
            onError={showError}
            onNotice={showNotice}
          />
        )}
        {tab === "approvals" && (
          <Approvals
            jobs={jobs}
            accounts={accounts}
            serverRunning={serverRunning}
            onRefresh={refreshData}
            onError={showError}
            onNotice={showNotice}
          />
        )}
        {tab === "jobs" && (
          <Jobs
            jobs={jobs}
            accounts={accounts}
            serverRunning={serverRunning}
            onRefresh={refreshData}
            onError={showError}
            onNotice={showNotice}
          />
        )}
        {tab === "logs" && (
          <Logs
            logs={logs}
            status={status}
            onError={showError}
            onNotice={showNotice}
          />
        )}
      </main>
    </div>
  );
}
