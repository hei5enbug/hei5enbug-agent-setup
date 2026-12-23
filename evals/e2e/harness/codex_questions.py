"""Run a Codex turn with a local client that answers native question requests."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

if __package__:
    from . import scripted_user
else:
    import scripted_user


QUESTION_TOOL = "request_user_input"
REQUEST_METHOD = "item/tool/requestUserInput"
QUESTION_ERRORS = {
    "error": scripted_user.QUESTION_ERROR,
    "exhausted": "No scripted reply remains for this question call.",
}


def question_response(message: dict, sheet: scripted_user.Sheet, log: Path) -> dict:
    params = message["params"]
    questions = params["questions"]
    outcome, replies = scripted_user.scripted_question_reply(sheet, QUESTION_TOOL, questions, log, params["itemId"])
    if error := QUESTION_ERRORS.get(outcome):
        return {"id": message["id"], "error": {"code": -32000, "message": error}}
    answers = {question["id"]: {"answers": [answer]} for question, answer in zip(questions, replies) if answer}
    return {"id": message["id"], "result": {"answers": answers}}


def rewrite_output(event: dict, log: Path) -> dict:
    outcome = scripted_user.recorded_outcome(log, event.get("tool_use_id"))
    if error := QUESTION_ERRORS.get(outcome):
        return {"decision": "block", "reason": json.dumps({"error": error})}
    status = scripted_user.QUESTION_OUTCOMES.get(outcome)
    if not status:
        return {}
    return {"continue": False, "reason": json.dumps(status)}


def drive(server_in, server_out, prompt: str, model: str, effort: str, sheet: scripted_user.Sheet, log: Path) -> int:
    def send(message: dict) -> None:
        server_in.write(json.dumps(message) + "\n")
        server_in.flush()

    def event(kind: str, **fields) -> None:
        print(json.dumps({"type": kind, **fields}), flush=True)

    send({"id": "initialize", "method": "initialize", "params": {
        "clientInfo": {"name": "eval-questions", "version": "1.0"},
        "capabilities": {"experimentalApi": True, "requestAttestation": False},
    }})
    thread_id = None
    for line in server_out:
        message = json.loads(line)
        method, request_id = message.get("method"), message.get("id")
        params = message.get("params") or {}
        if method == REQUEST_METHOD:
            send(question_response(message, sheet, log))
        elif method and request_id is not None:
            send({"id": request_id, "error": {"code": -32601, "message": f"Unsupported server request: {method}"}})
        elif not method and message.get("error"):
            event("error", message=str(message["error"]))
            return 1
        elif request_id == "initialize":
            send({"method": "initialized"})
            send({"id": "thread", "method": "thread/start", "params": {
                "model": model, "cwd": str(Path.cwd()), "sandbox": "danger-full-access", "approvalPolicy": "never",
            }})
        elif request_id == "thread":
            thread_id = message["result"]["thread"]["id"]
            event("thread.started", thread_id=thread_id)
            send({"id": "turn", "method": "turn/start", "params": {
                "threadId": thread_id, "effort": effort, "input": [{"type": "text", "text": prompt}],
            }})
        elif method == "error" and params.get("threadId") == thread_id:
            # A model request error, such as server_overloaded; with willRetry the app-server waits and tries again.
            error = params.get("error") or {}
            event("server.error", will_retry=bool(params.get("willRetry")), message=str(error.get("message", "")),
                  error_kind=str(error.get("codexErrorInfo") or ""), at=time.time())
        elif method == "item/completed" and params.get("threadId") == thread_id:
            item = params["item"]
            if item["type"] == "agentMessage" and item.get("delivery") != "async":
                event("item.completed", item={"type": "agent_message", "text": item["text"]})
        elif method == "turn/completed" and params.get("threadId") == thread_id:
            turn = params["turn"]
            if turn["status"] == "completed":
                event("turn.completed")
                return 0
            event("turn.failed", error=turn.get("error") or {"message": turn["status"]})
            return 1
    event("error", message="Codex app-server exited before the turn finished")
    return 1


def main() -> int:
    args = sys.argv[1:]
    if args[0] == "hook":
        print(json.dumps(rewrite_output(json.load(sys.stdin), Path(args[1]))))
        return 0
    codex, model, effort, sheet, log, prompt = args
    with subprocess.Popen(
        [codex, "app-server", "--enable", "default_mode_request_user_input"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
    ) as server:
        try:
            return drive(server.stdin, server.stdout, prompt, model, effort, scripted_user.load_sheet(sheet), Path(log))
        finally:
            if server.poll() is None:
                server.terminate()


if __name__ == "__main__":
    sys.exit(main())
