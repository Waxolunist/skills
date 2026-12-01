import * as assert from "assert";
import * as path from "path";
import { test } from "node:test";
import { CliError, awayFilePath, parseAwayState, parseCliOutput } from "../state";

test("away file follows XDG_CONFIG_HOME like the CLI", () => {
  assert.strictEqual(awayFilePath({}, "/home/u"), path.join("/home/u", ".config", "matrix", "away.json"));
  assert.strictEqual(awayFilePath({ XDG_CONFIG_HOME: "/xdg" }, "/home/u"), path.join("/xdg", "matrix", "away.json"));
});

test("missing, broken or disabled state is not away", () => {
  assert.deepStrictEqual(parseAwayState(undefined), { away: false });
  assert.deepStrictEqual(parseAwayState("{not json"), { away: false });
  assert.deepStrictEqual(parseAwayState('{"away": false, "room_id": "!r:x"}'), { away: false });
});

test("away state maps the CLI's fields", () => {
  const state = parseAwayState('{"away": true, "room_id": "!r:x", "timeout_minutes": 10, "since": "2026-01-01T00:00:00+00:00"}');
  assert.deepStrictEqual(state, { away: true, roomId: "!r:x", timeoutMinutes: 10, since: "2026-01-01T00:00:00+00:00" });
});

test("CLI errors become CliError with status and hint", () => {
  assert.throws(
    () => parseCliOutput('{"error": "Store is locked.", "status": 409, "hint": "Wait."}'),
    (error: unknown) => error instanceof CliError && error.status === 409 && error.message === "Store is locked. Wait.",
  );
  assert.throws(() => parseCliOutput("", "Traceback\nModuleNotFoundError: yaml"), /ModuleNotFoundError: yaml/);
});
