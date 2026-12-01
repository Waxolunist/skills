# Using MatrixClient from Python

Use the Matrix skill's client rather than calling Matrix directly. Add the
installed skill's `scripts` directory to the importing process's `sys.path`.
For this user-level installation:

```python
import asyncio
import sys
from pathlib import Path

scripts = Path.home().joinpath(".agents", "skills", "matrix", "scripts")
sys.path.insert(0, str(scripts))
from matrixcli.client import MatrixClient, MatrixError


async def main():
    client = MatrixClient()
    try:
        rooms = await client.room_list()
        messages = await client.message_read("!room:example.org", limit=20)
        # Use the results without logging decrypted messages.
    except MatrixError as error:
        print(error.to_dict())


asyncio.run(main())
```

The importing environment needs the dependencies in the Matrix skill's
`scripts\requirements.txt`; the CLI's separate bootstrap environment is not
automatically used by another process. All public operations are asynchronous:
`session_status()`, `session_login(password)`, `session_recover(recovery_key)`,
`room_list()`, `message_read(room_id, limit=20)`,
`message_send(room_id, body)`,
`message_ask(room_id, question, timeout_seconds=300, options=None, since=None)`,
`away_on(room_id, timeout_minutes=5)`; `away_status()` and `away_off()` are
synchronous. Their result dictionaries match the CLI.

Only send when the user requested or approved the message. Keep passwords,
tokens, recovery keys, and decrypted output out of logs. Constructor keyword
arguments can override the file for tests. The client uses and locks the same
per-account persistent device store as the CLI; do not run concurrent work
against the same device from another client or process.
