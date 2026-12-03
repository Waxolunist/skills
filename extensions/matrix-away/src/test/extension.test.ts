import * as assert from "assert";
import * as childProcess from "child_process";
import * as fs from "fs";
import Module = require("module");
import { test } from "node:test";
import { awayFilePath } from "../state";

test("away switches show progress until success, failure or room-picker cancellation", async (t) => {
  const commands = new Map<string, () => Promise<void>>();
  const contexts = new Map<string, boolean>();
  const errors: string[] = [];
  const { contributes }: {
    contributes: {
      commands: { command: string; icon?: string; enablement?: string }[];
      menus: Record<string, { command: string; when: string }[]>;
    };
  } = require("../../package.json");
  const matchesContext = (expression: string) => expression.split(" && ").every((term) =>
    term.startsWith("!") ? !contexts.get(term.slice(1)) : contexts.get(term),
  );
  const assertMenuCommands = (expected: string) => {
    for (const menu of ["agents/titleBar", "chat/input/status"]) {
      const visible = contributes.menus[menu].filter((entry) => matchesContext(entry.when));
      assert.deepStrictEqual(visible.map((entry) => entry.command), [expected]);
    }
  };
  const item = { text: "", tooltip: undefined as unknown, command: undefined as string | undefined, show() {}, dispose() {} };
  let roomId = "!room:example.org";
  let refresh = () => {};
  let complete: (error: Error | null, stdout: string, stderr: string) => void;
  let calls = 0;
  const originalRequire = Module.prototype.require;
  const originalRead = fs.readFileSync;
  t.mock.method(Module.prototype, "require", function (this: NodeJS.Module, id: string) {
    if (id !== "vscode") {
      return originalRequire.call(this, id);
    }
    return {
      StatusBarAlignment: { Right: 2 },
      MarkdownString: class {
        appendMarkdown() {}
      },
      commands: {
        registerCommand: (id: string, handler: () => Promise<void>) => {
          commands.set(id, handler);
          return { dispose() {} };
        },
        executeCommand: async (_command: string, key: string, value: boolean) => {
          contexts.set(key, value);
        },
      },
      window: {
        createStatusBarItem: () => item,
        createOutputChannel: () => ({ dispose() {} }),
        showErrorMessage: (message: string) => errors.push(message),
        showQuickPick: async () => undefined,
      },
      workspace: {
        getConfiguration: () => ({
          get: (key: string, fallback: unknown) => key === "roomId" ? roomId : fallback,
        }),
      },
    };
  });
  t.mock.method(fs, "readFileSync", (file: fs.PathOrFileDescriptor, options: Parameters<typeof fs.readFileSync>[1]) =>
    file === awayFilePath() ? '{"away":false}' : originalRead(file, options),
  );
  t.mock.method(fs, "watchFile", (_file: string, _options: unknown, listener: () => void) => {
    refresh = listener;
  });
  t.mock.method(fs, "existsSync", () => true);
  t.mock.method(childProcess, "execFile", (
    _file: string, _args: string[], _options: unknown,
    callback: typeof complete,
  ) => {
    calls++;
    complete = callback;
    return { stdin: { end() {} } };
  });
  const { activate }: {
    activate(context: { globalStorageUri: { fsPath: string }; subscriptions: { dispose(): void }[] }): void;
  } = require("../extension");
  activate({ globalStorageUri: { fsPath: process.cwd() }, subscriptions: [] });

  const assertIdle = () => {
    assert.strictEqual(contexts.get("matrixAway.isBusy"), false);
    assert.strictEqual(item.text, "$(bell) Available");
    assert.strictEqual(item.command, "matrixAway.toggle");
    assert.notStrictEqual(typeof item.tooltip, "string");
    assertMenuCommands("matrixAway.turnOn");
  };
  for (const [command, label] of [
    ["matrixAway.turnOn", "Turning away mode on…"],
    ["matrixAway.turnOff", "Turning away mode off…"],
  ]) {
    await t.test(`${command} stays busy through refreshes and ignores repeated clicks`, async () => {
      const pending = commands.get(command)!();
      await Promise.resolve();
      assert.strictEqual(contexts.get("matrixAway.isBusy"), true);
      assert.strictEqual(item.text, `$(sync~spin) ${label}`);
      assert.strictEqual(item.tooltip, label);
      assert.strictEqual(item.command, undefined);
      assertMenuCommands("matrixAway.changing");
      const indicator = contributes.commands.find((entry) => entry.command === "matrixAway.changing")!;
      assert.match(indicator.icon!, /~spin/);
      assert.strictEqual(indicator.enablement, "false");
      const callsBefore = calls;
      refresh();
      await commands.get("matrixAway.toggle")!();
      assert.strictEqual(calls, callsBefore);
      assert.strictEqual(item.text, `$(sync~spin) ${label}`);
      complete(null, "{}", "");
      await pending;
      assertIdle();
    });
  }
  await t.test("CLI failure restores the switch and reports the error", async () => {
    const pending = commands.get("matrixAway.turnOff")!();
    await Promise.resolve();
    complete(null, '{"error":"Store is locked.","status":409}', "");
    await pending;
    assertIdle();
    assert.match(errors[0], /Store is locked/);
    assert.strictEqual(errors.length, 1);
  });
  await t.test("cancelling room selection clears progress without changing away mode", async () => {
    roomId = "";
    const pending = commands.get("matrixAway.turnOn")!();
    await Promise.resolve();
    assert.strictEqual(contexts.get("matrixAway.isBusy"), true);
    const callsBefore = calls;
    complete(null, '{"rooms":[{"room_id":"!one:example.org"},{"room_id":"!two:example.org"}]}', "");
    await pending;
    assertIdle();
    assert.strictEqual(calls, callsBefore);
    assert.strictEqual(errors.length, 1);
  });
});
