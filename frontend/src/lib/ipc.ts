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

export const isTauriRuntime = (): boolean =>
  typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

export function toPreviewUrl(localPath: string | null): string | null {
  if (!localPath) return null;
  if (!isTauriRuntime()) return null;
  return convertFileSrc(localPath);
}

const buildPreviewConnection = (port: number, token: string): McpConnectionInfo => {
  const url = `http://127.0.0.1:${port}/mcp`;
  return {
    url,
    port,
    token,
    token_rotated_at: new Date().toISOString(),
    snippets: {
      claude_code: `claude mcp add --transport http insta-agent ${url} \\\n  --header "Authorization: Bearer ${token}"`,
      cursor: JSON.stringify(
        {
          mcpServers: {
            "insta-agent": {
              url,
              headers: { Authorization: `Bearer ${token}` },
            },
          },
        },
        null,
        2,
      ),
      agy: JSON.stringify(
        {
          mcpServers: {
            "insta-agent": {
              serverUrl: url,
              headers: { Authorization: `Bearer ${token}` },
            },
          },
        },
        null,
        2,
      ),
    },
  };
};

// Preview-mode in-memory state when running inside a plain browser (npm run dev / preview)
let previewPort = 38471;
let previewToken = "preview_token_not_for_production";
const previewStoppedStatus = (): ServerStatus => ({
  state: "stopped",
  mcp_port: previewPort,
  uptime_sec: null,
  version: "0.1.0-preview",
  ytdlp_version: null,
  ffmpeg_version: null,
  active_jobs: 0,
  last_error: null,
});

export async function serverStart(port?: number): Promise<ServerStatus> {
  if (!isTauriRuntime()) {
    if (port) previewPort = port;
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
    previewPort = port;
    return previewStoppedStatus();
  }
  return invoke<ServerStatus>("set_server_port", { port });
}

export async function pickFreePort(): Promise<number> {
  if (!isTauriRuntime()) return 38472 + Math.floor(Math.random() * 500);
  return invoke<number>("pick_free_port");
}

export async function getMcpConnectionInfo(): Promise<McpConnectionInfo> {
  if (!isTauriRuntime()) return buildPreviewConnection(previewPort, previewToken);
  return invoke<McpConnectionInfo>("get_mcp_connection_info");
}

export async function rotateMcpToken(): Promise<McpConnectionInfo> {
  if (!isTauriRuntime()) {
    previewToken = `preview_rot_${Date.now()}`;
    return buildPreviewConnection(previewPort, previewToken);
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
): Promise<InternalJob> {
  if (!isTauriRuntime()) {
    throw new Error("Job approval requires the Tauri desktop host.");
  }
  return invoke<InternalJob>("approve_job", { job_id, edited_caption });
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
