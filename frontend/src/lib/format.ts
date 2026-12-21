export function formatUptime(sec: number | null): string {
  if (sec === null || !Number.isFinite(sec)) return "—";
  const total = Math.floor(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}h ${m}m ${s}s`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

export function formatTimeSec(sec: number): string {
  const total = Math.max(0, Math.floor(sec));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const secStr = String(seconds).padStart(2, "0");
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${secStr}`;
  }
  return `${minutes}:${secStr}`;
}

export function formatClipRange(
  startSec: number | null | undefined,
  endSec: number | null | undefined,
): string | null {
  if (startSec == null || endSec == null) {
    return null;
  }
  return `${formatTimeSec(startSec)}–${formatTimeSec(endSec)}`;
}
