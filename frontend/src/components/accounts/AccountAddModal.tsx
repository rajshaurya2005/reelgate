import type { FormEvent } from "react";
import type { PostingMode } from "../../types";

export interface AddFormState {
  label: string;
  handle: string;
  username: string;
  password: string;
  totp_seed: string;
  posting_mode: PostingMode;
  cooldown_minutes: number;
  daily_cap: number;
  style_hint: string;
}

export const emptyAddForm = (): AddFormState => ({
  label: "",
  handle: "",
  username: "",
  password: "",
  totp_seed: "",
  posting_mode: "approval_required",
  cooldown_minutes: 15,
  daily_cap: 5,
  style_hint: "",
});

interface Props {
  form: AddFormState;
  busy: boolean;
  onChange: (next: AddFormState) => void;
  onSubmit: (e: FormEvent) => void;
  onClose: () => void;
}

export function AccountAddModal({
  form,
  busy,
  onChange,
  onSubmit,
  onClose,
}: Props) {
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form
        className="modal modal-wide"
        onClick={(e) => e.stopPropagation()}
        onSubmit={onSubmit}
      >
        <h2>Add Instagram Account</h2>
        <div className="form-grid">
          <label>
            Label
            <input
              required
              value={form.label}
              onChange={(e) => onChange({ ...form, label: e.target.value })}
              placeholder="Main Brand"
            />
          </label>
          <label>
            Handle
            <input
              required
              value={form.handle}
              onChange={(e) => onChange({ ...form, handle: e.target.value })}
              placeholder="@example"
            />
          </label>
          <label>
            Login Username
            <input
              required
              value={form.username}
              onChange={(e) => onChange({ ...form, username: e.target.value })}
            />
          </label>
          <label>
            Password
            <input
              required
              type="password"
              value={form.password}
              onChange={(e) => onChange({ ...form, password: e.target.value })}
            />
          </label>
          <label>
            TOTP Seed (optional)
            <input
              value={form.totp_seed}
              onChange={(e) => onChange({ ...form, totp_seed: e.target.value })}
              placeholder="Base32 2FA seed"
            />
          </label>
          <label>
            Posting Mode
            <select
              value={form.posting_mode}
              onChange={(e) =>
                onChange({ ...form, posting_mode: e.target.value as PostingMode })
              }
            >
              <option value="approval_required">approval_required (recommended)</option>
              <option value="auto_post">auto_post</option>
            </select>
          </label>
          <label>
            Cooldown (minutes)
            <input
              type="number"
              min={0}
              value={form.cooldown_minutes}
              onChange={(e) =>
                onChange({
                  ...form,
                  cooldown_minutes: Number.parseInt(e.target.value, 10) || 0,
                })
              }
            />
          </label>
          <label>
            Daily Cap
            <input
              type="number"
              min={1}
              value={form.daily_cap}
              onChange={(e) =>
                onChange({
                  ...form,
                  daily_cap: Math.max(1, Number.parseInt(e.target.value, 10) || 1),
                })
              }
            />
          </label>
        </div>
        <label className="full-width">
          Style Hint (optional, visible to MCP clients)
          <input
            value={form.style_hint}
            onChange={(e) => onChange({ ...form, style_hint: e.target.value })}
            placeholder="Concise, upbeat tone, 3-5 hashtags"
          />
        </label>
        <div className="modal-actions">
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={busy}>
            Save to Vault
          </button>
        </div>
      </form>
    </div>
  );
}
