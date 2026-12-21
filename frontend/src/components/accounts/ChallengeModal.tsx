import type { AccountMeta, ChallengeRequiredEvent } from "../../types";

interface Props {
  account: AccountMeta;
  challenge?: ChallengeRequiredEvent;
  code: string;
  busy: boolean;
  onCodeChange: (code: string) => void;
  onSubmit: (action?: "resend" | "continue" | "cancel") => void;
  onClose: () => void;
}

export function ChallengeModal({
  account,
  challenge,
  code,
  busy,
  onCodeChange,
  onSubmit,
  onClose,
}: Props) {
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h2>2FA / Challenge Required</h2>
        <p className="muted">
          Account <strong>{account.handle}</strong> needs verification.
          {challenge?.message && (
            <>
              <br />
              {challenge.message}
            </>
          )}
        </p>
        <label className="full-width">
          Verification Code
          <input
            value={code}
            onChange={(e) => onCodeChange(e.target.value)}
            placeholder="123456"
          />
        </label>
        <div className="modal-actions">
          <button className="btn" onClick={() => onSubmit("resend")} disabled={busy}>
            Resend
          </button>
          <button className="btn" onClick={() => onSubmit("cancel")} disabled={busy}>
            Cancel Challenge
          </button>
          <button className="btn btn-primary" onClick={() => onSubmit()} disabled={busy}>
            Submit Code
          </button>
        </div>
      </div>
    </div>
  );
}
