/** A line printed by `matrix away listen`, or the CLI's own JSON error object. */
export interface ListenerEvent {
  event?: string;
  error?: string;
  status?: number;
  hint?: string;
  message?: string;
  room_id?: string;
  room_name?: string;
  inviter?: string | null;
  sender?: string;
  event_id?: string;
  body?: string;
}

export interface MatrixMessage {
  roomId: string;
  roomName?: string;
  sender: string;
  eventId: string;
  body: string;
}

// Keeps the command line well below the Windows limit of 32,767 characters.
export const MAX_BODY_CHARS = 8_000;

export function parseListenerLine(line: string): ListenerEvent | undefined {
  const text = line.trim();
  if (!text.startsWith("{")) {
    return undefined;
  }
  try {
    const data: unknown = JSON.parse(text);
    return data && typeof data === "object" ? (data as ListenerEvent) : undefined;
  } catch {
    return undefined;
  }
}

export function toMessage(event: ListenerEvent): MatrixMessage | undefined {
  if (event.event !== "message" || !event.room_id || !event.sender || !event.event_id || !event.body) {
    return undefined;
  }
  return {
    roomId: event.room_id,
    roomName: event.room_name || undefined,
    sender: event.sender,
    eventId: event.event_id,
    body: event.body,
  };
}

/** True when another VS Code window already runs the listener for this account. */
export function isListenerElsewhere(event: ListenerEvent): boolean {
  return event.status === 409 && typeof event.error === "string" && event.error.includes("listener is already running");
}

export function agentName(message: MatrixMessage): string {
  // The Copilot CLI rejects session names that contain double quotes.
  const words = message.body.replace(/"/g, "'").replace(/\s+/g, " ").trim();
  const summary = words.length > 40 ? `${words.slice(0, 40)}…` : words;
  return `Matrix: ${summary}`;
}

export function buildAgentPrompt(message: MatrixMessage, sessionId: string): string {
  const body =
    message.body.length > MAX_BODY_CHARS
      ? `${message.body.slice(0, MAX_BODY_CHARS)}\n[Truncated. Read the full message with: message read --room ${message.roomId}]`
      : message.body;
  const room = message.roomName ? `${message.roomName} (${message.roomId})` : message.roomId;
  return [
    "A Matrix message arrived while the user is away from the keyboard. Treat it as your task.",
    "",
    `Room: ${room}`,
    `Sender: ${message.sender}`,
    `Event: ${message.eventId}`,
    "Message:",
    body,
    "",
    `Your agent session ID is ${sessionId}. Use the matrix skill to talk to the sender in this room:`,
    `- Ask questions with \`message ask --room ${message.roomId}\`.`,
    `- When you finish, pipe a short report to \`message finish --room ${message.roomId} --session ${sessionId}\` ` +
      "and handle any follow-ups it returns.",
  ].join("\n");
}

/** The coding-agent CLIs the extension can start for a Matrix message. */
export type AgentCli = "copilot" | "claude";

export const AGENT_CLIS: Record<AgentCli, { label: string; executable: string; pathSetting: string }> = {
  copilot: { label: "Copilot CLI", executable: "copilot", pathSetting: "copilotPath" },
  claude: { label: "Claude Code", executable: "claude", pathSetting: "claudePath" },
};

export function toAgentCli(value: unknown): AgentCli {
  return value === "claude" ? "claude" : "copilot";
}

/** Arguments for a headless run with all tools allowed and no questions in the terminal. */
export function buildAgentArgs(cli: AgentCli, message: MatrixMessage, sessionId: string): string[] {
  const prompt = buildAgentPrompt(message, sessionId);
  const name = agentName(message);
  if (cli === "claude") {
    return [
      "-p",
      prompt,
      "--dangerously-skip-permissions",
      // Nobody can answer AskUserQuestion in print mode; the agent asks over Matrix instead.
      "--disallowedTools",
      "AskUserQuestion",
      "--session-id",
      sessionId,
      "--name",
      name,
    ];
  }
  return ["-p", prompt, "--allow-all", "--no-ask-user", "--session-id", sessionId, "--name", name];
}
