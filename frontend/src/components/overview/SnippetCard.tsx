import type { McpConnectionInfo } from "../../types";

interface Props {
  connection: McpConnectionInfo;
  copiedKey: string | null;
  onCopy: (key: string, value: string) => void;
}

export function SnippetCard({ connection, copiedKey, onCopy }: Props) {
  return (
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
              onClick={() => onCopy("claude", connection.snippets.claude_code)}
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
              onClick={() => onCopy("cursor", connection.snippets.cursor)}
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
              onClick={() => onCopy("agy", connection.snippets.agy)}
            >
              {copiedKey === "agy" ? "Copied" : "Copy"}
            </button>
          </div>
          <pre className="code-box">{connection.snippets.agy}</pre>
        </div>
      </div>
    </section>
  );
}
