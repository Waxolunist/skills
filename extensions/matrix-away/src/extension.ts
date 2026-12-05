import { ChildProcess, execFile, spawn } from "child_process";
import { randomUUID } from "crypto";
import * as fs from "fs";
import * as path from "path";
import * as readline from "readline";
import * as vscode from "vscode";
import {
  AGENT_CLIS,
  ListenerEvent,
  MatrixMessage,
  agentName,
  buildAgentArgs,
  isListenerElsewhere,
  parseListenerLine,
  toAgentCli,
  toMessage,
} from "./agents";
import { AwayState, CliError, awayFilePath, defaultCliPath, parseAwayState, parseCliOutput } from "./state";

// The first run may create the skill's virtual environment, which takes a while.
const CLI_TIMEOUT_MS = 180_000;
const WATCH_INTERVAL_MS = 2_000;
// How often a window without the listener checks whether it can take over.
const LISTENER_RETRY_MS = 30_000;

let item: vscode.StatusBarItem;
let output: vscode.OutputChannel;
let agentLogDir: string;
let busy = false;
let listener: ChildProcess | undefined;
let retryTimer: NodeJS.Timeout | undefined;
let listenerWarned = false;
let deactivating = false;
const queuedMessages: MatrixMessage[] = [];
let runningAgents = 0;

export function activate(context: vscode.ExtensionContext): void {
  item = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  item.command = "matrixAway.toggle";
  output = vscode.window.createOutputChannel("Matrix Away");
  agentLogDir = path.join(context.globalStorageUri.fsPath, "agents");
  context.subscriptions.push(
    item,
    output,
    vscode.commands.registerCommand("matrixAway.toggle", toggle),
    vscode.commands.registerCommand("matrixAway.turnOn", turnOn),
    vscode.commands.registerCommand("matrixAway.turnOff", turnOff),
    { dispose: stopListener },
  );

  // Polling stat works even while away.json doesn't exist, and keeps all windows in sync.
  const file = awayFilePath();
  fs.watchFile(file, { interval: WATCH_INTERVAL_MS }, () => refresh());
  context.subscriptions.push({ dispose: () => fs.unwatchFile(file) });

  refresh();
  item.show();
}

export function deactivate(): void {
  stopListener();
}

function refresh(): void {
  render();
  syncListener();
}

function readState(): AwayState {
  try {
    return parseAwayState(fs.readFileSync(awayFilePath(), "utf8"));
  } catch {
    return { away: false };
  }
}

function render(): void {
  if (busy) {
    return;
  }
  const state = readState();
  item.command = "matrixAway.toggle";
  // Drives the title bar and chat input buttons, which only exist as menu items.
  void vscode.commands.executeCommand("setContext", "matrixAway.isAway", state.away);
  const tooltip = new vscode.MarkdownString();
  if (state.away) {
    item.text = "$(bell-dot) Away";
    item.backgroundColor = new vscode.ThemeColor("statusBarItem.warningBackground");
    tooltip.appendMarkdown(
      `**Matrix away mode is on.** Agents ask in \`${state.roomId ?? "?"}\` ` +
        `and wait ${state.timeoutMinutes} min per question.\n\nClick to turn it off.`,
    );
  } else {
    item.text = "$(bell) Available";
    item.backgroundColor = undefined;
    tooltip.appendMarkdown("**Matrix away mode is off.** Agents ask in chat.\n\nClick to turn it on.");
  }
  item.tooltip = tooltip;
}

async function toggle(): Promise<void> {
  await (readState().away ? turnOff() : turnOn());
}

async function turnOn(): Promise<void> {
  const config = vscode.workspace.getConfiguration("matrixAway");
  const timeout = config.get<number>("timeoutMinutes", 5);
  await withBusy("Turning away mode on…", async () => {
    const room = config.get<string>("roomId", "").trim() || (await pickRoom());
    if (!room) {
      return;
    }
    await runCli(["away", "on", "--room", room, "--timeout", String(timeout)]);
  });
}

async function turnOff(): Promise<void> {
  await withBusy("Turning away mode off…", () => runCli(["away", "off"]).then(() => undefined));
}

async function pickRoom(): Promise<string | undefined> {
  const result = await runCli(["room", "list"]);
  const rooms = Array.isArray(result.rooms) ? (result.rooms as Array<Record<string, unknown>>) : [];
  if (rooms.length === 0) {
    throw new CliError("The Matrix account hasn't joined any room.");
  }
  if (rooms.length === 1) {
    return String(rooms[0].room_id);
  }
  const picked = await vscode.window.showQuickPick(
    rooms.map((room) => ({
      label: String(room.name || room.room_id),
      description: String(room.room_id),
    })),
    { title: "Room for away-mode questions", placeHolder: "Set matrixAway.roomId to skip this step" },
  );
  return picked?.description;
}

async function withBusy(label: string, action: () => Promise<void>): Promise<void> {
  if (busy) {
    return;
  }
  busy = true;
  item.text = `$(sync~spin) ${label}`;
  item.tooltip = label;
  item.command = undefined;
  try {
    await vscode.commands.executeCommand("setContext", "matrixAway.isBusy", true);
    await action();
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    const extra = error instanceof CliError && error.status === 409
      ? " Another matrix command is running, for example an agent waiting for an answer. Try again when it's done."
      : "";
    void vscode.window.showErrorMessage(`Matrix away mode: ${message}${extra}`);
  } finally {
    busy = false;
    refresh();
    await vscode.commands.executeCommand("setContext", "matrixAway.isBusy", false);
  }
}

function cliCommand(): { python: string; cli: string } {
  const config = vscode.workspace.getConfiguration("matrixAway");
  const python = config.get<string>("pythonPath", "").trim() || (process.platform === "win32" ? "python" : "python3");
  const cli = config.get<string>("cliPath", "").trim() || defaultCliPath();
  if (!fs.existsSync(cli)) {
    throw new CliError(`The matrix CLI wasn't found at ${cli}. Install the matrix skill or set matrixAway.cliPath.`);
  }
  return { python, cli };
}

function runCli(args: string[], input?: string): Promise<Record<string, unknown>> {
  let command: { python: string; cli: string };
  try {
    command = cliCommand();
  } catch (error) {
    return Promise.reject(error);
  }
  const { python, cli } = command;
  return new Promise((resolve, reject) => {
    const child = execFile(
      python,
      [cli, ...args],
      { timeout: CLI_TIMEOUT_MS, windowsHide: true, env: { ...process.env, PYTHONUTF8: "1" } },
      (error, stdout, stderr) => {
        if (error && !stdout) {
          reject(new CliError(`Couldn't run ${python}: ${(stderr || error.message).trim()}`));
          return;
        }
        try {
          resolve(parseCliOutput(stdout, stderr));
        } catch (parseError) {
          reject(parseError);
        }
      },
    );
    child.stdin?.end(input ?? "");
  });
}

function log(text: string): void {
  output.appendLine(`[${new Date().toLocaleTimeString()}] ${text}`);
}

/** Keeps one `away listen` process per computer running while away mode is on. */
function syncListener(): void {
  if (deactivating || !readState().away) {
    // The listener exits by itself within one check after away mode is turned off.
    clearTimeout(retryTimer);
    retryTimer = undefined;
    return;
  }
  if (!listener && !retryTimer) {
    startListener();
  }
}

function scheduleListenerRetry(): void {
  if (deactivating || retryTimer) {
    return;
  }
  retryTimer = setTimeout(() => {
    retryTimer = undefined;
    syncListener();
  }, LISTENER_RETRY_MS);
}

function startListener(): void {
  let command: { python: string; cli: string };
  try {
    command = cliCommand();
  } catch (error) {
    reportListenerProblem(error instanceof Error ? error.message : String(error));
    scheduleListenerRetry();
    return;
  }
  const child = spawn(command.python, [command.cli, "away", "listen"], {
    windowsHide: true,
    env: { ...process.env, PYTHONUTF8: "1" },
    stdio: ["ignore", "pipe", "pipe"],
  });
  listener = child;
  let elsewhere = false;
  let problem: string | undefined;
  readline.createInterface({ input: child.stdout! }).on("line", (line) => {
    const event = parseListenerLine(line);
    if (!event) {
      log(line);
    } else if (typeof event.error === "string" && !event.event) {
      elsewhere = isListenerElsewhere(event);
      problem = event.hint ? `${event.error} ${event.hint}` : event.error;
      log(elsewhere ? "Another VS Code window runs the listener." : `Listener error: ${problem}`);
    } else {
      handleListenerEvent(event);
    }
  });
  readline.createInterface({ input: child.stderr! }).on("line", (line) => log(line));
  let closed = false;
  const onClosed = (reason: string) => {
    if (closed) {
      return;
    }
    closed = true;
    if (listener === child) {
      listener = undefined;
    }
    if (deactivating) {
      return;
    }
    if (!elsewhere && readState().away) {
      reportListenerProblem(problem || reason);
    }
    if (readState().away) {
      scheduleListenerRetry();
    }
  };
  child.on("error", (error) => onClosed(`Couldn't run ${command.python}: ${error.message}`));
  child.on("close", (code) => onClosed(`The listener stopped with exit code ${code}.`));
}

function reportListenerProblem(text: string): void {
  log(`Listener stopped: ${text} Retrying in ${LISTENER_RETRY_MS / 1000} s.`);
  if (!listenerWarned) {
    listenerWarned = true;
    void vscode.window.showWarningMessage(`Matrix away listener: ${text}`, "Show Log").then((choice) => {
      if (choice) {
        output.show();
      }
    });
  }
}

function stopListener(): void {
  deactivating = true;
  clearTimeout(retryTimer);
  retryTimer = undefined;
  listener?.kill();
  listener = undefined;
}

function handleListenerEvent(event: ListenerEvent): void {
  switch (event.event) {
    case "started":
      listenerWarned = false;
      log("Listening for Matrix messages in all joined rooms.");
      break;
    case "joined":
      log(`Joined ${event.room_id}${event.inviter ? `, invited by ${event.inviter}` : ""}.`);
      break;
    case "message": {
      const message = toMessage(event);
      if (message) {
        queuedMessages.push(message);
        log(`Message from ${message.sender} in ${message.roomName || message.roomId}.`);
        startQueuedAgents();
      }
      break;
    }
    case "stopped":
      log("Away mode is off; the listener stopped.");
      break;
    default:
      log(`${event.event ?? "event"}: ${event.message ?? event.error ?? JSON.stringify(event)}`);
  }
}

function startQueuedAgents(): void {
  const limit = Math.max(1, vscode.workspace.getConfiguration("matrixAway").get<number>("maxConcurrentAgents", 3));
  while (runningAgents < limit && queuedMessages.length > 0) {
    startAgent(queuedMessages.shift()!);
  }
  if (queuedMessages.length > 0) {
    log(`${queuedMessages.length} message(s) wait for a running agent to finish.`);
  }
}

/** Starts a headless Copilot CLI or Claude Code session with all tools allowed; it keeps running if VS Code closes. */
function startAgent(message: MatrixMessage): void {
  const config = vscode.workspace.getConfiguration("matrixAway");
  const folder = config.get<string>("agentFolder", "").trim() || vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  if (!folder || !fs.existsSync(folder)) {
    const text = `No folder for the agent${folder ? ` (${folder} doesn't exist)` : ""}. Set matrixAway.agentFolder.`;
    log(`Message from ${message.sender} was not handled: ${text}`);
    void vscode.window.showWarningMessage(`Matrix away mode: ${text}`);
    return;
  }
  const cli = toAgentCli(config.get<string>("agent", "copilot"));
  const { executable: defaultExecutable, pathSetting } = AGENT_CLIS[cli];
  const executable = config.get<string>(pathSetting, "").trim() || defaultExecutable;
  const sessionId = randomUUID();
  fs.mkdirSync(agentLogDir, { recursive: true });
  const logFile = path.join(agentLogDir, `${sessionId}.log`);
  const fd = fs.openSync(logFile, "a");
  let child: ChildProcess;
  try {
    child = spawn(executable, buildAgentArgs(cli, message, sessionId), {
      cwd: folder,
      detached: true,
      windowsHide: true,
      stdio: ["ignore", fd, fd],
    });
  } catch (error) {
    log(`Couldn't start ${executable}: ${error instanceof Error ? error.message : String(error)}. Set matrixAway.${pathSetting}.`);
    return;
  } finally {
    fs.closeSync(fd);
  }
  runningAgents++;
  log(`Started ${AGENT_CLIS[cli].label} agent "${agentName(message)}" (session ${sessionId}) in ${folder}. Log: ${logFile}`);
  let finished = false;
  const finish = (text: string, failed: boolean) => {
    if (finished) {
      return;
    }
    finished = true;
    runningAgents--;
    log(text);
    if (failed) {
      notifySender(message, sessionId, logFile);
    }
    startQueuedAgents();
  };
  child.on("error", (error) =>
    finish(`Couldn't start ${executable} for session ${sessionId}: ${error.message}. Set matrixAway.${pathSetting}.`, true),
  );
  child.on("exit", (code) => finish(`Agent session ${sessionId} ended with exit code ${code}.`, code !== 0));
  child.unref();
}

/** Tells the room that its message wasn't handled, so the sender isn't left waiting. */
function notifySender(message: MatrixMessage, sessionId: string, logFile: string): void {
  let detail = "";
  try {
    // Only the CLI's own error line; other output may contain the agent's work.
    detail = fs.readFileSync(logFile, "utf8").split(/\r?\n/).find((line) => line.startsWith("Error:"))?.slice(0, 200) ?? "";
  } catch {
    // The log may not exist when the executable couldn't be started.
  }
  const text = `The agent for your message failed (session ${sessionId})${detail ? `: ${detail}` : "."}`;
  runCli(["message", "send", "--room", message.roomId], text).catch((error) =>
    log(`Couldn't report the failure to ${message.roomId}: ${error instanceof Error ? error.message : String(error)}`),
  );
}
