# Maintaining the Matrix skill

Run the focused tests before and after modifying the client or CLI:

```powershell
python -m pip install -r scripts\requirements.txt -r scripts\requirements-dev.txt
python -m pytest -q -p no:cacheprovider scripts\tests
```

Run these commands from the skill directory in a dedicated development
environment. Tests use an ephemeral loopback mock homeserver and synthetic
credentials; they do not require or contact a real Matrix account. The
end-to-end test exercises the real pinned SDK, encrypted ciphertext on the
wire, key sharing between devices, and backup recovery across separate
processes. It does not prove real-server SSO or cross-signing verification.

The async `MatrixClient` owns the protocol, device store, and safety checks.
`matrixcli\commands` maps CLI operations to the same public methods. Keep both
surfaces in sync and preserve the JSON/error contract. Passwords and recovery
keys are interactive-only on the CLI; never put real tokens or secrets in
output, arguments, fixtures, or logs.

`matrixcli\replies.py` coordinates questions and completion follow-ups through
an account-scoped SQLite queue and a separate OS polling lock. Never hold the
device lock while sleeping, deliver an ambiguous reply to multiple requests,
or retry a send whose outcome is unknown. Test multiple CLI processes sharing
one config/store as well as encrypted replies and the exact 300-second
completion deadline.

Do not silently regenerate an existing device's keys, change account
cross-signing settings, or disable encryption. Preserve the store's exclusive
lock, device ID and fingerprint checks, explicit unknown-encryption refusal,
and uncertain-send outcome. Change the SDK pin only with matching API and
encrypted round-trip validation. Helper files are vendored with this skill; no
other skill installation is required.
