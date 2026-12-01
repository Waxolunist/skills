import * as os from "os";
import * as path from "path";

export interface AwayState {
  away: boolean;
  roomId?: string;
  timeoutMinutes?: number;
  since?: string;
}

/** Same location the matrix CLI uses: $XDG_CONFIG_HOME/matrix or ~/.config/matrix. */
export function awayFilePath(env: NodeJS.ProcessEnv = process.env, home: string = os.homedir()): string {
  const base = env.XDG_CONFIG_HOME || path.join(home, ".config");
  return path.join(base, "matrix", "away.json");
}

export function defaultCliPath(home: string = os.homedir()): string {
  return path.join(home, ".agents", "skills", "matrix", "scripts", "matrix");
}

/** Mirrors MatrixClient.away_status: a missing, unreadable or false state means "not away". */
export function parseAwayState(text: string | undefined): AwayState {
  if (!text) {
    return { away: false };
  }
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return { away: false };
  }
  if (!data || typeof data !== "object" || !(data as Record<string, unknown>).away) {
    return { away: false };
  }
  const record = data as Record<string, unknown>;
  return {
    away: true,
    roomId: typeof record.room_id === "string" ? record.room_id : undefined,
    timeoutMinutes: typeof record.timeout_minutes === "number" ? record.timeout_minutes : 5,
    since: typeof record.since === "string" ? record.since : undefined,
  };
}

export class CliError extends Error {
  constructor(message: string, readonly status?: number) {
    super(message);
  }
}

/** The CLI prints one JSON object on stdout; errors carry an `error` key and exit code 1. */
export function parseCliOutput(stdout: string, stderr = ""): Record<string, unknown> {
  let data: unknown;
  try {
    data = JSON.parse(stdout);
  } catch {
    const detail = (stderr || stdout).trim().split(/\r?\n/).pop() || "no output";
    throw new CliError(`The matrix CLI did not return JSON: ${detail}`);
  }
  if (!data || typeof data !== "object") {
    throw new CliError("The matrix CLI returned an unexpected result.");
  }
  const record = data as Record<string, unknown>;
  if (typeof record.error === "string") {
    const hint = typeof record.hint === "string" ? ` ${record.hint}` : "";
    throw new CliError(record.error + hint, typeof record.status === "number" ? record.status : undefined);
  }
  return record;
}
