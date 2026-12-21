import type { AccountMeta, ChallengeRequiredEvent } from "../../types";

interface Props {
  account: AccountMeta;
  challenge?: ChallengeRequiredEvent;
  serverRunning: boolean;
  busy: boolean;
  copied: boolean;
  onCopyId: () => void;
  onResolveChallenge: () => void;
  onTestLogin: () => void;
  onEdit: () => void;
  onDelete: () => void;
}

export function AccountCard({
  account,
  challenge,
  serverRunning,
  busy,
  copied,
  onCopyId,
  onResolveChallenge,
  onTestLogin,
  onEdit,
  onDelete,
}: Props) {
  return (
    <section className="card account-card">
      <div className="account-card-top">
        <div>
          <div className="account-heading">
            <strong>{account.label}</strong>
            <span className="muted">{account.handle}</span>
            <span className={`pill pill-${account.status}`}>{account.status}</span>
          </div>
          <div className="account-meta-row">
            <code className="mono small">{account.account_id}</code>
            <button className="btn btn-xs" onClick={onCopyId}>
              {copied ? "Copied" : "Copy ID"}
            </button>
            <span className="tag">{account.posting_mode}</span>
            <span className="tag">Cooldown: {account.cooldown_minutes}m</span>
            <span className="tag">
              Daily: {account.daily_used}/{account.daily_cap} ({account.daily_remaining} left)
            </span>
          </div>
          {account.style_hint && (
            <p className="muted small style-hint">Style hint: {account.style_hint}</p>
          )}
          {account.last_error && (
            <p className="error-text small">{account.last_error}</p>
          )}
        </div>

        <div className="button-row compact">
          {(account.status === "challenge_required" || challenge) && (
            <button
              className="btn btn-sm btn-warning"
              disabled={!serverRunning || busy}
              onClick={onResolveChallenge}
            >
              Resolve Challenge
            </button>
          )}
          <button
            className="btn btn-sm"
            disabled={!serverRunning || busy}
            onClick={onTestLogin}
          >
            Test / Re-login
          </button>
          <button
            className="btn btn-sm"
            disabled={!serverRunning || busy}
            onClick={onEdit}
          >
            Edit
          </button>
          <button
            className="btn btn-sm btn-danger-outline"
            disabled={!serverRunning || busy}
            onClick={onDelete}
          >
            Remove
          </button>
        </div>
      </div>
    </section>
  );
}
