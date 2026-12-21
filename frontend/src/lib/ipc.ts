import { convertFileSrc, invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import type {
  AccountAddInput,
  AccountMeta,
  AccountUpdateInput,
  ApprovalCreatedEvent,
  ChallengeRequiredEvent,
  ChallengeSubmitResult,
  DiagnosticsExport,
  InternalJob,
  JobsPage,
  LogLine,
  McpConnectionInfo,
  ServerStatus,
  TestLoginResult,
  YtDlpUpdateCheck,
  YtDlpUpdateResult,
} from "../types";
import {
  buildPreviewConnection,
  previewStoppedStatus,
  rotatePreviewToken,
  setPreviewPort,
} from "./preview";

export const isTauriRuntime = (): boolean =>
  typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

export function toPreviewUrl(localPath: string | null): string | null {
  if (!localPath) return null;
  if (!isTauriRuntime()) return null;
  return convertFileSrc(localPath);
}

export async function serverStart(port?: number): Promise<ServerStatus> {
  if (!isTauriRuntime()) {
    if (port) setPreviewPort(port);
    return { ...previewStoppedStatus(), state: "running", uptime_sec: 1 };
  }
  return invoke<ServerStatus>("server_start", port !== undefined ? { port } : {});
}

export async function serverStop(): Promise<ServerStatus> {
  if (!isTauriRuntime()) return previewStoppedStatus();
  return invoke<ServerStatus>("server_stop");
}

export async function serverRestart(): Promise<ServerStatus> {
  if (!isTauriRuntime()) {
    return { ...previewStoppedStatus(), state: "running", uptime_sec: 1 };
  }
  return invoke<ServerStatus>("server_restart");
}

export async function serverStatus(): Promise<ServerStatus> {
  if (!isTauriRuntime()) return previewStoppedStatus();
  return invoke<ServerStatus>("server_status");
}

export async function setServerPort(port: number): Promise<ServerStatus> {
  if (!isTauriRuntime()) {
    setPreviewPort(port);
    return previewStoppedStatus();
  }
  return invoke<ServerStatus>("set_server_port", { port });
}

export async function pickFreePort(): Promise<number> {
  if (!isTauriRuntime()) return 38472 + Math.floor(Math.random() * 500);
  return invoke<number>("pick_free_port");
}

export async function getMcpConnectionInfo(): Promise<McpConnectionInfo> {
  if (!isTauriRuntime()) return buildPreviewConnection();
  return invoke<McpConnectionInfo>("get_mcp_connection_info");
}

export async function rotateMcpToken(): Promise<McpConnectionInfo> {
  if (!isTauriRuntime()) {
    return buildPreviewConnection(undefined, rotatePreviewToken());
  }
  return invoke<McpConnectionInfo>("rotate_mcp_token");
}

export async function listAccounts(): Promise<AccountMeta[]> {
  if (!isTauriRuntime()) return [];
  return invoke<AccountMeta[]>("list_accounts");
}

export async function accountAdd(input: AccountAddInput): Promise<AccountMeta> {
  if (!isTauriRuntime()) {
    throw new Error("Account management requires the Tauri desktop host.");
  }
  return invoke<AccountMeta>("account_add", { ...input });
}

export async function accountUpdateSettings(
  input: AccountUpdateInput,
): Promise<AccountMeta> {
  if (!isTauriRuntime()) {
    throw new Error("Account management requires the Tauri desktop host.");
  }
  return invoke<AccountMeta>("account_update_settings", { ...input });
}

export async function accountDelete(account_id: string): Promise<{ ok: boolean }> {
  if (!isTauriRuntime()) {
    throw new Error("Account management requires the Tauri desktop host.");
  }
  return invoke<{ ok: boolean }>("account_delete", { account_id });
}

export async function accountTestLogin(
  account_id: string,
): Promise<TestLoginResult> {
  if (!isTauriRuntime()) {
    throw new Error("Login testing requires the Tauri desktop host.");
  }
  return invoke<TestLoginResult>("account_test_login", { account_id });
}

export async function accountSubmitChallenge(
  account_id: string,
  code?: string,
  action?: "resend" | "continue" | "cancel",
): Promise<ChallengeSubmitResult> {
  if (!isTauriRuntime()) {
    throw new Error("Challenge submission requires the Tauri desktop host.");
  }
  return invoke<ChallengeSubmitResult>("account_submit_challenge", {
    account_id,
    code,
    action,
  });
}

export async function listJobs(params?: {
  account_id?: string;
  status?: string;
  limit?: number;
  offset?: number;
}): Promise<JobsPage> {
  if (!isTauriRuntime()) return { jobs: [], total: 0 };
  return invoke<JobsPage>("list_jobs", params ?? {});
}

export async function getJob(job_id: string): Promise<InternalJob> {
  if (!isTauriRuntime()) {
    throw new Error("Job lookup requires the Tauri desktop host.");
  }
  return invoke<InternalJob>("get_job", { job_id });
}

export async function approveJob(
  job_id: string,
  edited_caption?: string,
  scheduled_for?: string,
): Promise<InternalJob> {
  if (!isTauriRuntime()) {
    throw new Error("Job approval requires the Tauri desktop host.");
  }
  return invoke<InternalJob>("approve_job", {
    job_id,
    edited_caption,
    scheduled_for,
  });
}

export async function updateJobCover(
  job_id: string,
  timestamp_sec: number,
): Promise<InternalJob> {
  if (!isTauriRuntime()) {
    throw new Error("Cover frame selection requires the Tauri desktop host.");
  }
  return invoke<InternalJob>("update_job_cover", { job_id, timestamp_sec });
}

export async function rejectJob(
  job_id: string,
  reason?: string,
): Promise<InternalJob> {
  if (!isTauriRuntime()) {
    throw new Error("Job rejection requires the Tauri desktop host.");
  }
  return invoke<InternalJob>("reject_job", { job_id, reason });
}

export async function cancelJob(job_id: string): Promise<InternalJob> {
  if (!isTauriRuntime()) {
    throw new Error("Job cancellation requires the Tauri desktop host.");
  }
  return invoke<InternalJob>("cancel_job", { job_id });
}

export async function checkYtDlpUpdate(): Promise<YtDlpUpdateCheck> {
  if (!isTauriRuntime()) {
    return {
      current_version: null,
      latest_version: null,
      update_available: false,
    };
  }
  return invoke<YtDlpUpdateCheck>("check_ytdlp_update");
}

export async function updateYtDlp(): Promise<YtDlpUpdateResult> {
  if (!isTauriRuntime()) {
    throw new Error("Binary updates require the Tauri desktop host.");
  }
  return invoke<YtDlpUpdateResult>("update_ytdlp");
}

export async function getRecentLogs(): Promise<LogLine[]> {
  if (!isTauriRuntime()) {
    return [
      {
        ts: new Date().toISOString(),
        level: "INFO",
        logger: "preview",
        message: "Running in browser preview mode (Tauri host not attached).",
      },
    ];
  }
  return invoke<LogLine[]>("get_recent_logs");
}

export async function exportDiagnostics(): Promise<DiagnosticsExport> {
  if (!isTauriRuntime()) {
    throw new Error("Diagnostics export requires the Tauri desktop host.");
  }
  return invoke<DiagnosticsExport>("export_diagnostics");
}

async function safeListen<T>(
  eventName: string,
  handler: (payload: T) => void,
): Promise<UnlistenFn> {
  if (!isTauriRuntime()) {
    return () => {};
  }
  return listen<T>(eventName, (event) => handler(event.payload));
}

export const onSidecarStatus = (cb: (status: ServerStatus) => void) =>
  safeListen<ServerStatus>("sidecar:status", cb);

export const onJobUpdated = (cb: (payload: { job: InternalJob }) => void) =>
  safeListen<{ job: InternalJob }>("job:updated", cb);

export const onApprovalCreated = (cb: (payload: ApprovalCreatedEvent) => void) =>
  safeListen<ApprovalCreatedEvent>("approval:created", cb);

export const onChallengeRequired = (cb: (payload: ChallengeRequiredEvent) => void) =>
  safeListen<ChallengeRequiredEvent>("account:challenge_required", cb);

export const onLogLine = (cb: (payload: LogLine) => void) =>
  safeListen<LogLine>("log:line", cb);
