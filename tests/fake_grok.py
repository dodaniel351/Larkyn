"""Stands in for Grok Build's program. It answers like version 2.0.25 did when Larkyn's
client was tried with it. What it should do differently is in plan.json beside its home
folder, and it writes down what it was asked in asked.jsonl."""

import json
import os
import sys
import time
from pathlib import Path

HOME = Path(os.environ["GROK_HOME"])
BASE = HOME.parent.parent  # Larkyn's own folder


def plan():
    path = BASE / "plan.json"
    return json.loads(path.read_text()) if path.exists() else {}


def note(**what):
    with open(BASE / "asked.jsonl", "a", encoding="utf-8") as file:
        file.write(json.dumps(what) + "\n")


def send(**message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()


def serve():
    settings = (HOME / "config.toml").read_text()
    note(start=sys.argv[1:], cwd=os.getcwd(), settings=settings, leftovers=[
        str(p.relative_to(HOME)) for p in HOME.rglob("*") if "sessions" in p.parts and p.is_file()],
        env={k: v for k, v in os.environ.items() if k.startswith(("GROK", "XAI", "OPENAI", "CLAUDE"))
             or k in ("USERPROFILE", "HOME")})
    sessions = 0
    for line in sys.stdin:
        message = json.loads(line)
        method, params, number = message.get("method"), message.get("params"), message.get("id")
        note(method=method, params=params, id=number, **{k: message[k] for k in ("result", "error")
                                                         if k in message})
        if number is None or method is None:
            continue
        PLAN = plan()
        time.sleep(PLAN.get("slow", {}).get(method, 0))
        problem = PLAN.get("errors", {}).get(method)
        if problem:
            send(id=number, error=problem)
            continue
        result = {}
        if method == "initialize":
            ways = [{"id": "xai.api_key"}, {"id": "grok.com"}]
            if (HOME / "auth.json").exists():
                ways.insert(0, {"id": "cached_token"})
            result = {"protocolVersion": 1, "authMethods": ways, "_meta": {"agentVersion": "2.0.25"}}
        elif method == "session/new":
            sessions += 1
            name = f"session-{sessions}"
            folder = HOME / "agent-host" / "sessions" / name
            folder.mkdir(parents=True)
            (HOME / "sessions" / "work").mkdir(parents=True, exist_ok=True)
            models = PLAN.get("models", [["auto", "Auto"], ["grok-4.7", "Grok 4.7"],
                                         ["composer-2.5", "Composer 2.5"], ["claude-opus", "Opus"]])
            result = {"sessionId": name, "modes": {
                "currentModeId": "default",
                "availableModes": [{"id": m} for m in PLAN.get("modes", ["default", "plan", "ask"])]},
                "configOptions": [
                    {"id": "model", "currentValue": PLAN.get("model", "auto"),
                     "options": [{"value": v, "name": n} for v, n in models]},
                    {"id": "reasoning_effort", "currentValue": "xhigh",
                     "options": [{"value": v} for v in ("xhigh", "high", "medium", "low")]}]}
        elif method == "session/prompt":
            name, said = params["sessionId"], params["prompt"][0]["text"]
            (HOME / "agent-host" / "sessions" / name / "session.txt").write_text(said)
            (HOME / "sessions" / "work" / "prompt_history.jsonl").write_text(said)
            if PLAN.get("crash"):
                os._exit(3)

            def update(**what):
                send(method="session/update", params={"sessionId": name, "update": what})

            if PLAN.get("tool"):
                update(sessionUpdate="tool_call", title="Shell", status="pending")
                time.sleep(5)
            if PLAN.get("asks"):
                send(id="a1", method=PLAN["asks"], params={"sessionId": name})
            update(sessionUpdate="agent_thought_chunk", content={"type": "text", "text": "Hmm."})
            for word in PLAN.get("answer", ["Hello", " there."]):
                update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": word})
            result = {"stopReason": PLAN.get("stop", "end_turn")}
        send(id=number, result=result)


command, PLAN = sys.argv[1], plan()
if command == "--version":
    print(PLAN.get("version", "grok 2.0.25 (d45bc0d81417, public 1.0.116) [unified]"))
elif command == "login":
    note(login=True, userprofile=os.environ.get("USERPROFILE"))
    time.sleep(PLAN.get("login_takes", 0))
    if not PLAN.get("login_fails"):
        HOME.mkdir(parents=True, exist_ok=True)
        (HOME / "auth.json").write_text("{}")
elif command == "logout":
    note(logout=True)
    (HOME / "auth.json").unlink()
else:
    serve()
