import type { McpConnectionInfo, ServerStatus } from "../../types";

interface Props {
  status: ServerStatus;
  connection: McpConnectionInfo | null;
  portInput: string;
  busy: boolean;
  isRunning: boolean;
  showToken: boolean;
  copiedKey: string | null;
  onPortInputChange: (value: string) => void;
  onSavePort: () => void;
  onPickFreePort: () => void;
  onCopy: (key: string, value: string) => void;
  onToggleToken: () => void;
  onRequestRotate: () => void;
}

export function PortAuthCard({
  status,
  connection,
  portInput,
  busy,
  isRunning,
  showToken,
  copiedKey,
  onPortInputChange,
  onSavePort,
  onPickFreePort,
  onCopy,
  onToggleToken,
  onRequestRotate,
}: Props) {
  const maskedToken = connection
    ? showToken
      ? connection.token
      : `${connection.token.slice(0, 6)}${"•".repeat(24)}${connection.token.slice(-4)}`
    : "—";

  const endpointUrl = connection?.url ?? `http://127.0.0.1:${status.mcp_port}/mcp`;

  return (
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
            onChange={(e) => onPortInputChange(e.target.value)}
            disabled={isRunning}
          />
          <button
            className="btn"
            disabled={busy || isRunning}
            onClick={onSavePort}
          >
            Apply
          </button>
          <button
            className="btn"
            disabled={busy || isRunning}
            onClick={onPickFreePort}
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
          <code className="mono truncate">{endpointUrl}</code>
          <button
            className="btn btn-sm"
            onClick={() => onCopy("url", endpointUrl)}
          >
            {copiedKey === "url" ? "Copied" : "Copy"}
          </button>
        </div>
      </div>

      <div className="field-block">
        <label>Bearer Token</label>
        <div className="copy-row">
          <code className="mono truncate">{maskedToken}</code>
          <button className="btn btn-sm" onClick={onToggleToken}>
            {showToken ? "Hide" : "Reveal"}
          </button>
          <button
            className="btn btn-sm"
            disabled={!connection}
            onClick={() => connection && onCopy("token", connection.token)}
          >
            {copiedKey === "token" ? "Copied" : "Copy"}
          </button>
          <button
            className="btn btn-sm btn-danger-outline"
            disabled={busy}
            onClick={onRequestRotate}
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
  );
}
