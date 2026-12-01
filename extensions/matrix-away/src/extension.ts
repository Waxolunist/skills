import { execFile } from "child_process";
import * as fs from "fs";
import * as vscode from "vscode";
import { AwayState, CliError, awayFilePath, defaultCliPath, parseAwayState, parseCliOutput } from "./state";

// The first run may create the skill's virtual environment, which takes a while.
const CLI_TIMEOUT_MS = 180_000;
const WATCH_INTERVAL_MS = 2_000;

let item: vscode.StatusBarItem;
let busy = false;

export function activate(context: vscode.ExtensionContext): void {
  item = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  item.command = "matrixAway.toggle";
  context.subscriptions.push(
    item,
    vscode.commands.registerCommand("matrixAway.toggle", toggle),
    vscode.commands.registerCommand("matrixAway.turnOn", turnOn),
    vscode.commands.registerCommand("matrixAway.turnOff", turnOff),
  );

  // Polling stat works even while away.json doesn't exist, and keeps all windows in sync.
  const file = awayFilePath();
  fs.watchFile(file, { interval: WATCH_INTERVAL_MS }, () => render());
  context.subscriptions.push({ dispose: () => fs.unwatchFile(file) });

  render();
  item.show();
}

export function deactivate(): void {}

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
  try {
    await action();
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    const extra = error instanceof CliError && error.status === 409
      ? " Another matrix command is running, for example an agent waiting for an answer. Try again when it's done."
      : "";
    void vscode.window.showErrorMessage(`Matrix away mode: ${message}${extra}`);
  } finally {
    busy = false;
    render();
  }
}

function runCli(args: string[]): Promise<Record<string, unknown>> {
  const config = vscode.workspace.getConfiguration("matrixAway");
  const python = config.get<string>("pythonPath", "").trim() || (process.platform === "win32" ? "python" : "python3");
  const cli = config.get<string>("cliPath", "").trim() || defaultCliPath();
  if (!fs.existsSync(cli)) {
    return Promise.reject(
      new CliError(`The matrix CLI wasn't found at ${cli}. Install the matrix skill or set matrixAway.cliPath.`),
    );
  }
  return new Promise((resolve, reject) => {
    execFile(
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
  });
}
