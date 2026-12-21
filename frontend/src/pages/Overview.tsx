import { useEffect, useState } from "react";
import { PortAuthCard } from "../components/overview/PortAuthCard";
import { RotateTokenModal } from "../components/overview/RotateTokenModal";
import { ServerLifecycleCard } from "../components/overview/ServerLifecycleCard";
import { SnippetCard } from "../components/overview/SnippetCard";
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
        <ServerLifecycleCard
          status={status}
          busy={busy}
          isRunning={isRunning}
          isTransitioning={isTransitioning}
          onStart={() => {
            const parsed = Number.parseInt(portInput, 10);
            runAction(() =>
              serverStart(Number.isInteger(parsed) && parsed > 0 ? parsed : undefined),
            );
          }}
          onStop={() => runAction(serverStop)}
          onRestart={() => runAction(serverRestart)}
        />

        <PortAuthCard
          status={status}
          connection={connection}
          portInput={portInput}
          busy={busy}
          isRunning={isRunning}
          showToken={showToken}
          copiedKey={copiedKey}
          onPortInputChange={setPortInput}
          onSavePort={handleSavePort}
          onPickFreePort={handlePickFreePort}
          onCopy={copy}
          onToggleToken={() => setShowToken((v) => !v)}
          onRequestRotate={() => setConfirmRotate(true)}
        />
      </div>

      {connection && (
        <SnippetCard connection={connection} copiedKey={copiedKey} onCopy={copy} />
      )}

      {confirmRotate && (
        <RotateTokenModal
          busy={busy}
          onConfirm={handleRotate}
          onClose={() => setConfirmRotate(false)}
        />
      )}
    </div>
  );
}
