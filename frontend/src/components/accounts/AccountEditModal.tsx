import { useState, type FormEvent } from "react";
import type { AccountMeta, AccountUpdateInput, PostingMode } from "../../types";

interface Props {
  account: AccountMeta;
  busy: boolean;
  onSave: (input: AccountUpdateInput) => Promise<void>;
  onClose: () => void;
}

export function AccountEditModal({ account, busy, onSave, onClose }: Props) {
  const [label, setLabel] = useState(account.label);
  const [handle, setHandle] = useState(account.handle);
  const [postingMode, setPostingMode] = useState<PostingMode>(account.posting_mode);
  const [cooldown, setCooldown] = useState(account.cooldown_minutes);
  const [dailyCap, setDailyCap] = useState(account.daily_cap);
  const [styleHint, setStyleHint] = useState(account.style_hint ?? "");

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    await onSave({
      account_id: account.account_id,
      label,
      handle,
      posting_mode: postingMode,
      cooldown_minutes: cooldown,
      daily_cap: dailyCap,
      style_hint: styleHint.trim() || undefined,
    });
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form
        className="modal modal-wide"
        onClick={(e) => e.stopPropagation()}
        onSubmit={handleSubmit}
      >
        <h2>Edit {account.handle}</h2>
        <div className="form-grid">
          <label>
            Label
            <input
              required
              value={label}
              onChange={(e) => setLabel(e.target.value)}
            />
          </label>
          <label>
            Handle
            <input
              required
              value={handle}
              onChange={(e) => setHandle(e.target.value)}
            />
          </label>
          <label>
            Posting Mode
            <select
              value={postingMode}
              onChange={(e) => setPostingMode(e.target.value as PostingMode)}
            >
              <option value="approval_required">approval_required</option>
              <option value="auto_post">auto_post</option>
            </select>
          </label>
          <label>
            Cooldown (minutes)
            <input
              type="number"
              min={0}
              value={cooldown}
              onChange={(e) => setCooldown(Number.parseInt(e.target.value, 10) || 0)}
            />
          </label>
          <label>
            Daily Cap
            <input
              type="number"
              min={1}
              value={dailyCap}
              onChange={(e) =>
                setDailyCap(Math.max(1, Number.parseInt(e.target.value, 10) || 1))
              }
            />
          </label>
        </div>
        <label className="full-width">
          Style Hint
          <input
            value={styleHint}
            onChange={(e) => setStyleHint(e.target.value)}
          />
        </label>
        <div className="modal-actions">
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={busy}>
            Save Settings
          </button>
        </div>
      </form>
    </div>
  );
}
