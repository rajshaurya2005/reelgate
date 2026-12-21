import { useEffect, useState } from "react";
import {
  pickFreePort,
  rotateMcpToken,
  serverRestart,
  serverStart,
  serverStop,
  setServerPort,
} from "../lib/ipc";
import type { McpConnectionInfo, ServerStatus } from "../types";

interface Props {
  status: ServerStatus;
  connection: McpConnectionInfo | null;
  onStatusChange: (next: ServerStatus) => void;
  onConnectionChange: (next: McpConnectionInfo) => void;
  onError: (msg: string) => void;
}

function formatUptime(sec: number | null): string {
  if (sec === null || !Number.isFinite(sec)) return "—";
  const total = Math.floor(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}h ${m}m ${s}s`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

export function Overview({
  status,
  connection,
  onStatusChange,
  onConnectionChange,
  onError,
}: Props) {
  const [portInput, setPortInput] = useState(String(status.mcp_port || 38471));
  const [busy, setBusy] = useState(false);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [showToken, setShowToken] = useState(false);
  const [confirmRotate, setConfirmRotate] = useState(false);

  useEffect(() => {
    setPortInput(String(status.mcp_port));
  }, [status.mcp_port]);

  const copy = async (key: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedKey(key);
      setTimeout(() => setCopiedKey((k) => (k === key ? null : k)), 1500);
    } catch {
      onError("Clipboard write failed.");
    }
  };

  const runAction = async (fn: () => Promise<ServerStatus>) => {
    setBusy(true);
    try {
      const next = await fn();
      onStatusChange(next);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleSavePort = async () => {
    const parsed = Number.parseInt(portInput, 10);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 65535) {
      onError("Port must be between 1 and 65535.");
      return;
    }
    await runAction(() => setServerPort(parsed));
  };

  const handlePickFreePort = async () => {
    setBusy(true);
    try {
      const free = await pickFreePort();
      setPortInput(String(free));
      const next = await setServerPort(free);
      onStatusChange(next);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleRotate = async () => {
    setBusy(true);
    try {
      const updated = await rotateMcpToken();
      onConnectionChange(updated);
      setConfirmRotate(false);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const maskedToken = connection
    ? showToken
      ? connection.token
      : `${connection.token.slice(0, 6)}${"•".repeat(24)}${connection.token.slice(-4)}`
    : "—";

  const isRunning = status.state === "running";
  const isTransitioning = status.state === "starting" || status.state === "stopping";

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1>Overview &amp; MCP Setup</h1>
          <p className="muted">
            Manage the local loopback MCP server and copy client configuration snippets.
          </p>
        </div>
        <span className={`pill pill-${status.state}`}>{status.state.toUpperCase()}</span>
      </div>

      {status.last_error && <div className="banner banner-error">{status.last_error}</div>}

      <div className="card-grid">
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
              onClick={() => {
                const parsed = Number.parseInt(portInput, 10);
                runAction(() =>
                  serverStart(Number.isInteger(parsed) && parsed > 0 ? parsed : undefined),
                );
              }}
            >
              Start Server
            </button>
            <button
              className="btn"
              disabled={busy || !isRunning}
              onClick={() => runAction(serverStop)}
            >
              Stop
            </button>
            <button
              className="btn"
              disabled={busy || isTransitioning}
              onClick={() => runAction(serverRestart)}
            >
              Restart
            </button>
          </div>
        </section>

        <section className="card">
          <div className="card-title">Port &amp; Authentication</div>
          <div className="field-inline">
            <label htmlFor="mcp-port-input">Loopback Port (127.0.0.1)</label>
            <div className="input-group">
              <input
                id="mcp-port-input"
                type="number"
                min={1}
                max={65535}
                value={portInput}
                onChange={(e) => setPortInput(e.target.value)}
                disabled={isRunning}
              />
              <button
                className="btn"
                disabled={busy || isRunning}
                onClick={handleSavePort}
              >
                Apply
              </button>
              <button
                className="btn"
                disabled={busy || isRunning}
                onClick={handlePickFreePort}
              >
                Pick Free Port
              </button>
            </div>
            {isRunning && (
              <span className="hint">Stop the server before changing its port.</span>
            )}
          </div>

          <div className="field-block">
            <label>MCP Endpoint URL</label>
            <div className="copy-row">
              <code className="mono truncate">
                {connection?.url ?? `http://127.0.0.1:${status.mcp_port}/mcp`}
              </code>
              <button
                className="btn btn-sm"
                onClick={() =>
                  copy("url", connection?.url ?? `http://127.0.0.1:${status.mcp_port}/mcp`)
                }
              >
                {copiedKey === "url" ? "Copied" : "Copy"}
              </button>
            </div>
          </div>

          <div className="field-block">
            <label>Bearer Token</label>
            <div className="copy-row">
              <code className="mono truncate">{maskedToken}</code>
              <button className="btn btn-sm" onClick={() => setShowToken((v) => !v)}>
                {showToken ? "Hide" : "Reveal"}
              </button>
              <button
                className="btn btn-sm"
                disabled={!connection}
                onClick={() => connection && copy("token", connection.token)}
              >
                {copiedKey === "token" ? "Copied" : "Copy"}
              </button>
              <button
                className="btn btn-sm btn-danger-outline"
                disabled={busy}
                onClick={() => setConfirmRotate(true)}
              >
                Rotate Token
              </button>
            </div>
            {connection?.token_rotated_at && (
              <span className="hint">
                Last rotated: {new Date(connection.token_rotated_at).toLocaleString()}
              </span>
            )}
          </div>
        </section>
      </div>

      {connection && (
        <section className="card">
          <div className="card-title">MCP Client Snippets</div>
          <p className="muted small">
            All snippets strictly bind to <code>127.0.0.1</code> (never{" "}
            <code>localhost</code>).
          </p>

          <div className="snippet-grid">
            <div className="snippet-block">
              <div className="snippet-header">
                <span>Claude Code</span>
                <button
                  className="btn btn-sm"
                  onClick={() => copy("claude", connection.snippets.claude_code)}
                >
                  {copiedKey === "claude" ? "Copied" : "Copy"}
                </button>
              </div>
              <pre className="code-box">{connection.snippets.claude_code}</pre>
            </div>

            <div className="snippet-block">
              <div className="snippet-header">
                <span>Cursor (.cursor/mcp.json)</span>
                <button
                  className="btn btn-sm"
                  onClick={() => copy("cursor", connection.snippets.cursor)}
                >
                  {copiedKey === "cursor" ? "Copied" : "Copy"}
                </button>
              </div>
              <pre className="code-box">{connection.snippets.cursor}</pre>
            </div>

            <div className="snippet-block">
              <div className="snippet-header">
                <span>agy CLI (mcp_config.json)</span>
                <button
                  className="btn btn-sm"
                  onClick={() => copy("agy", connection.snippets.agy)}
                >
                  {copiedKey === "agy" ? "Copied" : "Copy"}
                </button>
              </div>
              <pre className="code-box">{connection.snippets.agy}</pre>
            </div>
          </div>
        </section>
      )}

      {confirmRotate && (
        <div className="modal-backdrop" onClick={() => setConfirmRotate(false)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <h2>Rotate MCP Bearer Token?</h2>
            <p className="muted">
              The current token will be immediately revoked. Existing connected clients
              (Claude Code, Cursor, agy CLI) will start receiving <code>401 Unauthorized</code>{" "}
              until updated with the new snippet.
            </p>
            <div className="modal-actions">
              <button className="btn" onClick={() => setConfirmRotate(false)}>
                Cancel
              </button>
              <button
                className="btn btn-danger"
                disabled={busy}
                onClick={handleRotate}
              >
                Rotate &amp; Revoke Old Token
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
