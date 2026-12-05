import * as assert from "assert";
import { test } from "node:test";
import { MAX_BODY_CHARS, buildAgentArgs, isListenerElsewhere, parseListenerLine, toAgentCli, toMessage } from "../agents";

const message = {
  roomId: "!room:example.org",
  roomName: "Ops",
  sender: "@eve:example.org",
  eventId: "$event",
  body: 'Fix "the build"\nand report back',
};

test("listener lines become messages; other output and incomplete events are ignored", () => {
  const line = JSON.stringify({ event: "message", room_id: "!r:x", room_name: "", sender: "@a:x", event_id: "$e", body: "Hi" });
  assert.deepStrictEqual(toMessage(parseListenerLine(line)!), {
    roomId: "!r:x",
    roomName: undefined,
    sender: "@a:x",
    eventId: "$e",
    body: "Hi",
  });
  assert.strictEqual(parseListenerLine("Creating the virtual environment…"), undefined);
  assert.strictEqual(toMessage({ event: "message", room_id: "!r:x", sender: "@a:x", event_id: "$e" }), undefined);
});

test("only the duplicate-listener error means another window owns the listener", () => {
  assert.ok(isListenerElsewhere({ error: "Another away listener is already running on this computer.", status: 409 }));
  assert.ok(!isListenerElsewhere({ error: "The Matrix device store is already in use.", status: 409 }));
});

test("the Copilot agent runs headless with all tools and reports to the sender's room", () => {
  const args = buildAgentArgs("copilot", message, "1234");
  assert.deepStrictEqual(args.slice(2), ["--allow-all", "--no-ask-user", "--session-id", "1234", "--name", "Matrix: Fix 'the build' and report back"]);
  assert.strictEqual(args[0], "-p");
  assert.ok(args[1].includes(message.body));
  assert.ok(args[1].includes("message finish --room !room:example.org --session 1234"));
  assert.ok(args[1].includes("Sender: @eve:example.org"));
});

test("the Claude agent runs headless with all tools and can't ask in the terminal", () => {
  const args = buildAgentArgs("claude", message, "1234");
  assert.deepStrictEqual(args.slice(2), [
    "--dangerously-skip-permissions",
    "--disallowedTools",
    "AskUserQuestion",
    "--session-id",
    "1234",
    "--name",
    "Matrix: Fix 'the build' and report back",
  ]);
  assert.strictEqual(args[0], "-p");
  assert.strictEqual(args[1], buildAgentArgs("copilot", message, "1234")[1]);
});

test("unknown agent settings fall back to Copilot", () => {
  assert.strictEqual(toAgentCli("claude"), "claude");
  assert.strictEqual(toAgentCli("codex"), "copilot");
  assert.strictEqual(toAgentCli(undefined), "copilot");
});

test("long messages are truncated with a pointer to the full text", () => {
  const prompt = buildAgentArgs("copilot", { ...message, body: "x".repeat(MAX_BODY_CHARS + 10) }, "1")[1];
  assert.ok(!prompt.includes("x".repeat(MAX_BODY_CHARS + 1)));
  assert.ok(prompt.includes("message read --room !room:example.org"));
});
