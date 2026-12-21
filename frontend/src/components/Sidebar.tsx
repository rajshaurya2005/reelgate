import { isTauriRuntime } from "../lib/ipc";
import type { ServerStatus, TabId } from "../types";

const NAV_ITEMS: { id: TabId; label: string }[] = [
  { id: "overview", label: "Overview & MCP" },
  { id: "accounts", label: "Accounts" },
  { id: "approvals", label: "Approvals" },
  { id: "jobs", label: "Jobs" },
  { id: "logs", label: "Logs & Binaries" },
];

interface Props {
  tab: TabId;
  status: ServerStatus;
  pendingApprovalsCount: number;
  onSelectTab: (tab: TabId) => void;
}

export function Sidebar({
  tab,
  status,
  pendingApprovalsCount,
  onSelectTab,
}: Props) {
  return (
    <aside className="sidebar">
      <div className="brand">
        <img className="brand-logo" src="/logo.svg" alt="reelgate logo" />
        <div>
          <div className="brand-name">reelgate</div>
          <div className="brand-sub">MCP Desktop Host</div>
        </div>
      </div>

      <nav className="nav">
        {NAV_ITEMS.map((item) => (
          <button
            key={item.id}
            className={`nav-item ${tab === item.id ? "active" : ""}`}
            onClick={() => onSelectTab(item.id)}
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
  );
}
