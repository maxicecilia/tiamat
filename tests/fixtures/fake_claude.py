"""Stands in for `claude -p ... --output-format stream-json` in review chat tests."""

import json
import os
import sys
import time

args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
session = args[args.index("--resume") + 1] if "--resume" in args else "sess-1"


def emit(event):
    print(json.dumps({"session_id": session, "parent_tool_use_id": None, **event}), flush=True)


if os.getenv("FAKE_MODE") == "fail":
    print("Not logged in", file=sys.stderr)
    sys.exit(1)
if os.getenv("FAKE_MODE") == "stderr":
    sys.stderr.write("x" * 1_000_000)
    sys.stderr.flush()
emit({"type": "system", "subtype": "init"})
if os.getenv("FAKE_MODE") == "hang":
    time.sleep(60)
emit(
    {
        "type": "assistant",
        "message": {
            "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "gh pr view 7"}}]
        },
    }
)
emit(
    {
        "type": "stream_event",
        "parent_tool_use_id": "sub",
        "event": {
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": "subagent noise"},
        },
    }
)
for chunk in ("You said: ", prompt):
    emit(
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "text_delta", "text": chunk},
            },
        }
    )
emit({"type": "result", "subtype": "success", "is_error": False, "result": "done"})
