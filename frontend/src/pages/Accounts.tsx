import { useState, type FormEvent } from "react";
import {
  AccountAddModal,
  emptyAddForm,
  type AddFormState,
} from "../components/accounts/AccountAddModal";
import { AccountCard } from "../components/accounts/AccountCard";
import { AccountEditModal } from "../components/accounts/AccountEditModal";
import { ChallengeModal } from "../components/accounts/ChallengeModal";
import {
  accountAdd,
  accountDelete,
  accountSubmitChallenge,
  accountTestLogin,
  accountUpdateSettings,
} from "../lib/ipc";
import type {
  AccountMeta,
  AccountUpdateInput,
  ChallengeRequiredEvent,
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
  const [challengeAccount, setChallengeAccount] = useState<AccountMeta | null>(null);
  const [challengeCode, setChallengeCode] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const handleAdd = async (e: FormEvent) => {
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

  const handleEditSave = async (input: AccountUpdateInput) => {
    setBusyId(input.account_id);
    try {
      await accountUpdateSettings(input);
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
          {accounts.map((acc) => (
            <AccountCard
              key={acc.account_id}
              account={acc}
              challenge={pendingChallenges[acc.account_id]}
              serverRunning={serverRunning}
              busy={busyId === acc.account_id}
              copied={copiedId === acc.account_id}
              onCopyId={() => copyAccountId(acc.account_id)}
              onResolveChallenge={() => setChallengeAccount(acc)}
              onTestLogin={() => handleTestLogin(acc)}
              onEdit={() => setEditing(acc)}
              onDelete={() => handleDelete(acc)}
            />
          ))}
        </div>
      )}

      {showAdd && (
        <AccountAddModal
          form={addForm}
          busy={busyId === "add"}
          onChange={setAddForm}
          onSubmit={handleAdd}
          onClose={() => setShowAdd(false)}
        />
      )}

      {editing && (
        <AccountEditModal
          key={editing.account_id}
          account={editing}
          busy={busyId === editing.account_id}
          onSave={handleEditSave}
          onClose={() => setEditing(null)}
        />
      )}

      {challengeAccount && (
        <ChallengeModal
          account={challengeAccount}
          challenge={pendingChallenges[challengeAccount.account_id]}
          code={challengeCode}
          busy={busyId === challengeAccount.account_id}
          onCodeChange={setChallengeCode}
          onSubmit={handleChallengeSubmit}
          onClose={() => setChallengeAccount(null)}
        />
      )}
    </div>
  );
}
