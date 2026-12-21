import { useState } from "react";
import {
  accountAdd,
  accountDelete,
  accountSubmitChallenge,
  accountTestLogin,
  accountUpdateSettings,
} from "../lib/ipc";
import type {
  AccountMeta,
  ChallengeRequiredEvent,
  PostingMode,
} from "../types";

interface Props {
  accounts: AccountMeta[];
  serverRunning: boolean;
  pendingChallenges: Record<string, ChallengeRequiredEvent>;
  onRefresh: () => Promise<void>;
  onChallengeResolved: (accountId: string) => void;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}

interface AddFormState {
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

const emptyAddForm = (): AddFormState => ({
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

export function Accounts({
  accounts,
  serverRunning,
  pendingChallenges,
  onRefresh,
  onChallengeResolved,
  onError,
  onNotice,
}: Props) {
  const [showAdd, setShowAdd] = useState(false);
  const [addForm, setAddForm] = useState<AddFormState>(emptyAddForm);
  const [editing, setEditing] = useState<AccountMeta | null>(null);
  const [editMode, setEditMode] = useState<PostingMode>("approval_required");
  const [editLabel, setEditLabel] = useState("");
  const [editHandle, setEditHandle] = useState("");
  const [editCooldown, setEditCooldown] = useState(15);
  const [editCap, setEditCap] = useState(5);
  const [editStyle, setEditStyle] = useState("");
  const [challengeAccount, setChallengeAccount] = useState<AccountMeta | null>(null);
  const [challengeCode, setChallengeCode] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const openEdit = (acc: AccountMeta) => {
    setEditing(acc);
    setEditLabel(acc.label);
    setEditHandle(acc.handle);
    setEditMode(acc.posting_mode);
    setEditCooldown(acc.cooldown_minutes);
    setEditCap(acc.daily_cap);
    setEditStyle(acc.style_hint ?? "");
  };

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusyId("add");
    try {
      await accountAdd({
        ...addForm,
        totp_seed: addForm.totp_seed.trim() || undefined,
        style_hint: addForm.style_hint.trim() || undefined,
      });
      setShowAdd(false);
      setAddForm(emptyAddForm());
      onNotice("Account saved securely to encrypted vault.");
      await onRefresh();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleEditSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editing) return;
    setBusyId(editing.account_id);
    try {
      await accountUpdateSettings({
        account_id: editing.account_id,
        label: editLabel,
        handle: editHandle,
        posting_mode: editMode,
        cooldown_minutes: editCooldown,
        daily_cap: editCap,
        style_hint: editStyle.trim() || undefined,
      });
      setEditing(null);
      onNotice("Account settings updated.");
      await onRefresh();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (acc: AccountMeta) => {
    if (!window.confirm(`Remove account ${acc.handle} (${acc.label}) and purge vault secrets?`)) {
      return;
    }
    setBusyId(acc.account_id);
    try {
      await accountDelete(acc.account_id);
      onNotice(`Removed ${acc.handle}.`);
      await onRefresh();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleTestLogin = async (acc: AccountMeta) => {
    setBusyId(acc.account_id);
    try {
      const res = await accountTestLogin(acc.account_id);
      if (res.status === "challenge_required") {
        setChallengeAccount(acc);
        onNotice(`Challenge required for ${acc.handle}.`);
      } else if (res.ok) {
        onNotice(`Session verified for ${res.handle ?? acc.handle}.`);
      } else {
        onError(res.error ?? `Login test failed (${res.status}).`);
      }
      await onRefresh();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleChallengeSubmit = async (action?: "resend" | "continue" | "cancel") => {
    if (!challengeAccount) return;
    setBusyId(challengeAccount.account_id);
    try {
      const res = await accountSubmitChallenge(
        challengeAccount.account_id,
        action ? undefined : challengeCode.trim(),
        action,
      );
      if (res.status === "ready") {
        onChallengeResolved(challengeAccount.account_id);
        setChallengeAccount(null);
        setChallengeCode("");
        onNotice(`Account ${challengeAccount.handle} verified and ready.`);
      } else if (action === "cancel") {
        onChallengeResolved(challengeAccount.account_id);
        setChallengeAccount(null);
        setChallengeCode("");
      } else {
        onNotice(res.message ?? `Status: ${res.status}`);
      }
      await onRefresh();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const copyAccountId = async (id: string) => {
    try {
      await navigator.clipboard.writeText(id);
      setCopiedId(id);
      setTimeout(() => setCopiedId((prev) => (prev === id ? null : prev)), 1400);
    } catch {
      onError("Failed to copy account_id.");
    }
  };

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1>Accounts</h1>
          <p className="muted">
            Credentials and TOTP seeds are stored only in the AES-256-GCM vault. Default
            posting mode is <code>approval_required</code>.
          </p>
        </div>
        <button
          className="btn btn-primary"
          disabled={!serverRunning}
          onClick={() => setShowAdd(true)}
          title={!serverRunning ? "Start the server to add accounts" : undefined}
        >
          + Add Account
        </button>
      </div>

      {!serverRunning && (
        <div className="banner banner-info">
          Server is stopped — showing read-only cached accounts from SQLite. Start the
          server to add, edit, or test logins.
        </div>
      )}

      {accounts.length === 0 ? (
        <div className="card empty-state">
          <p>No Instagram accounts configured yet.</p>
          <span className="muted small">
            Start the MCP server, then add an account to begin publishing Reels.
          </span>
        </div>
      ) : (
        <div className="account-list">
          {accounts.map((acc) => {
            const challenge = pendingChallenges[acc.account_id];
            const busy = busyId === acc.account_id;
            return (
              <section className="card account-card" key={acc.account_id}>
                <div className="account-card-top">
                  <div>
                    <div className="account-heading">
                      <strong>{acc.label}</strong>
                      <span className="muted">{acc.handle}</span>
                      <span className={`pill pill-${acc.status}`}>{acc.status}</span>
                    </div>
                    <div className="account-meta-row">
                      <code className="mono small">{acc.account_id}</code>
                      <button
                        className="btn btn-xs"
                        onClick={() => copyAccountId(acc.account_id)}
                      >
                        {copiedId === acc.account_id ? "Copied" : "Copy ID"}
                      </button>
                      <span className="tag">{acc.posting_mode}</span>
                      <span className="tag">
                        Cooldown: {acc.cooldown_minutes}m
                      </span>
                      <span className="tag">
                        Daily: {acc.daily_used}/{acc.daily_cap} ({acc.daily_remaining} left)
                      </span>
                    </div>
                    {acc.style_hint && (
                      <p className="muted small style-hint">Style hint: {acc.style_hint}</p>
                    )}
                    {acc.last_error && (
                      <p className="error-text small">{acc.last_error}</p>
                    )}
                  </div>

                  <div className="button-row compact">
                    {(acc.status === "challenge_required" || challenge) && (
                      <button
                        className="btn btn-sm btn-warning"
                        disabled={!serverRunning || busy}
                        onClick={() => setChallengeAccount(acc)}
                      >
                        Resolve Challenge
                      </button>
                    )}
                    <button
                      className="btn btn-sm"
                      disabled={!serverRunning || busy}
                      onClick={() => handleTestLogin(acc)}
                    >
                      Test / Re-login
                    </button>
                    <button
                      className="btn btn-sm"
                      disabled={!serverRunning || busy}
                      onClick={() => openEdit(acc)}
                    >
                      Edit
                    </button>
                    <button
                      className="btn btn-sm btn-danger-outline"
                      disabled={!serverRunning || busy}
                      onClick={() => handleDelete(acc)}
                    >
                      Remove
                    </button>
                  </div>
                </div>
              </section>
            );
          })}
        </div>
      )}

      {showAdd && (
        <div className="modal-backdrop" onClick={() => setShowAdd(false)}>
          <form
            className="modal modal-wide"
            onClick={(e) => e.stopPropagation()}
            onSubmit={handleAdd}
          >
            <h2>Add Instagram Account</h2>
            <div className="form-grid">
              <label>
                Label
                <input
                  required
                  value={addForm.label}
                  onChange={(e) => setAddForm({ ...addForm, label: e.target.value })}
                  placeholder="Main Brand"
                />
              </label>
              <label>
                Handle
                <input
                  required
                  value={addForm.handle}
                  onChange={(e) => setAddForm({ ...addForm, handle: e.target.value })}
                  placeholder="@example"
                />
              </label>
              <label>
                Login Username
                <input
                  required
                  value={addForm.username}
                  onChange={(e) => setAddForm({ ...addForm, username: e.target.value })}
                />
              </label>
              <label>
                Password
                <input
                  required
                  type="password"
                  value={addForm.password}
                  onChange={(e) => setAddForm({ ...addForm, password: e.target.value })}
                />
              </label>
              <label>
                TOTP Seed (optional)
                <input
                  value={addForm.totp_seed}
                  onChange={(e) => setAddForm({ ...addForm, totp_seed: e.target.value })}
                  placeholder="Base32 2FA seed"
                />
              </label>
              <label>
                Posting Mode
                <select
                  value={addForm.posting_mode}
                  onChange={(e) =>
                    setAddForm({ ...addForm, posting_mode: e.target.value as PostingMode })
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
                  value={addForm.cooldown_minutes}
                  onChange={(e) =>
                    setAddForm({
                      ...addForm,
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
                  value={addForm.daily_cap}
                  onChange={(e) =>
                    setAddForm({
                      ...addForm,
                      daily_cap: Math.max(1, Number.parseInt(e.target.value, 10) || 1),
                    })
                  }
                />
              </label>
            </div>
            <label className="full-width">
              Style Hint (optional, visible to MCP clients)
              <input
                value={addForm.style_hint}
                onChange={(e) => setAddForm({ ...addForm, style_hint: e.target.value })}
                placeholder="Concise, upbeat tone, 3-5 hashtags"
              />
            </label>
            <div className="modal-actions">
              <button type="button" className="btn" onClick={() => setShowAdd(false)}>
                Cancel
              </button>
              <button type="submit" className="btn btn-primary" disabled={busyId === "add"}>
                Save to Vault
              </button>
            </div>
          </form>
        </div>
      )}

      {editing && (
        <div className="modal-backdrop" onClick={() => setEditing(null)}>
          <form
            className="modal modal-wide"
            onClick={(e) => e.stopPropagation()}
            onSubmit={handleEditSave}
          >
            <h2>Edit {editing.handle}</h2>
            <div className="form-grid">
              <label>
                Label
                <input
                  required
                  value={editLabel}
                  onChange={(e) => setEditLabel(e.target.value)}
                />
              </label>
              <label>
                Handle
                <input
                  required
                  value={editHandle}
                  onChange={(e) => setEditHandle(e.target.value)}
                />
              </label>
              <label>
                Posting Mode
                <select
                  value={editMode}
                  onChange={(e) => setEditMode(e.target.value as PostingMode)}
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
                  value={editCooldown}
                  onChange={(e) =>
                    setEditCooldown(Number.parseInt(e.target.value, 10) || 0)
                  }
                />
              </label>
              <label>
                Daily Cap
                <input
                  type="number"
                  min={1}
                  value={editCap}
                  onChange={(e) =>
                    setEditCap(Math.max(1, Number.parseInt(e.target.value, 10) || 1))
                  }
                />
              </label>
            </div>
            <label className="full-width">
              Style Hint
              <input
                value={editStyle}
                onChange={(e) => setEditStyle(e.target.value)}
              />
            </label>
            <div className="modal-actions">
              <button type="button" className="btn" onClick={() => setEditing(null)}>
                Cancel
              </button>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={busyId === editing.account_id}
              >
                Save Settings
              </button>
            </div>
          </form>
        </div>
      )}

      {challengeAccount && (
        <div className="modal-backdrop" onClick={() => setChallengeAccount(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <h2>2FA / Challenge Required</h2>
            <p className="muted">
              Account <strong>{challengeAccount.handle}</strong> needs verification.
              {pendingChallenges[challengeAccount.account_id]?.message && (
                <>
                  <br />
                  {pendingChallenges[challengeAccount.account_id].message}
                </>
              )}
            </p>
            <label className="full-width">
              Verification Code
              <input
                value={challengeCode}
                onChange={(e) => setChallengeCode(e.target.value)}
                placeholder="123456"
              />
            </label>
            <div className="modal-actions">
              <button
                className="btn"
                onClick={() => handleChallengeSubmit("resend")}
                disabled={busyId === challengeAccount.account_id}
              >
                Resend
              </button>
              <button
                className="btn"
                onClick={() => handleChallengeSubmit("cancel")}
                disabled={busyId === challengeAccount.account_id}
              >
                Cancel Challenge
              </button>
              <button
                className="btn btn-primary"
                onClick={() => handleChallengeSubmit()}
                disabled={busyId === challengeAccount.account_id}
              >
                Submit Code
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
