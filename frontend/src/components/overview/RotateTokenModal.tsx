interface Props {
  busy: boolean;
  onConfirm: () => void;
  onClose: () => void;
}

export function RotateTokenModal({ busy, onConfirm, onClose }: Props) {
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h2>Rotate MCP Bearer Token?</h2>
        <p className="muted">
          The current token will be immediately revoked. Existing connected clients
          (Claude Code, Cursor, agy CLI) will start receiving <code>401 Unauthorized</code>{" "}
          until updated with the new snippet.
        </p>
        <div className="modal-actions">
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-danger" disabled={busy} onClick={onConfirm}>
            Rotate &amp; Revoke Old Token
          </button>
        </div>
      </div>
    </div>
  );
}
