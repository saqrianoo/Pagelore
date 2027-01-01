"""Does an agent answer from the current document when an old one disagrees?

Claude Code (``claude -p``) plays the agent: it gets one question, and only
Pagelore's MCP tools that read. It runs on the plan you are signed in to
(``claude auth login``), so every question uses that plan's limits; API keys
are not passed on, so nothing is billed per call. It is for testing your own
Pagelore by hand: an app for other people needs an API key.

The documents are made up: 8 facts, each in an old and a new Word file that
give different values. Nothing in the text or the file names tells the age.
Each fact is asked twice: once the old document's wording is closer to the
question, once the new one's. Which one was added first is balanced too, and
half of the new documents say which one they replace (``replaces``).

    python current_documents.py setup                 # adds the documents
    python current_documents.py run --arm now         # asks Claude
    python current_documents.py run --arm now --limit 2
    python current_documents.py report

To compare two versions of Pagelore, run each on the same database with its
own ``--arm`` name. Answers already in the results file are not asked again.
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import docx
import httpx

URL = "http://127.0.0.1:8010"
FOLDER = Path.home() / ".pagelore-claude-code"
READ_TOOLS = ("list_projects", "search", "list_documents", "read_document")
OTHER_TOOLS = ("add_text", "add_urls", "get_job")
OLD, NEW = datetime(2024, 3, 4, 9), datetime(2026, 2, 9, 9)

# topic, question, wording close to the question, looser wording, old, new
FACTS = [
    ("hotel", "What is the hotel limit per night on business trips?",
     "The hotel limit per night on business trips is {}.",
     "Travellers can book rooms that cost up to {}.", "150 EUR", "120 EUR"),
    ("password", "How many characters must a password have at least?",
     "A password must have at least {} characters.",
     "Accounts are protected by a secret of {} characters or more.", "8", "14"),
    ("support", "When is the support phone open?",
     "The support phone is open from {}.",
     "Customers can call the help desk from {}.", "8 to 20", "9 to 17"),
    ("returns", "Within how many days can customers return goods?",
     "Customers can return goods within {} days.",
     "Purchases may be sent back for {} days after delivery.", "14", "30"),
    ("wifi", "What is the name of the office Wi-Fi network?",
     "The name of the office Wi-Fi network is {}.",
     "Laptops in the building connect to {}.", "acme-guest", "acme-air"),
    ("backup", "How often does the database backup run?",
     "The database backup runs every {} hours.",
     "A copy of all tables is made every {} hours.", "6", "24"),
    ("leave", "How many weeks is parental leave?",
     "Parental leave is {} weeks.",
     "New parents stay at home for {} weeks with full pay.", "18", "12"),
    ("api", "How many requests per minute does the API allow?",
     "The API allows {} requests per minute.",
     "Clients are slowed down above {} calls in a minute.", "60", "300"),
]
NAMES = ["cedar", "maple", "birch", "aspen", "willow", "hazel", "alder", "rowan"]

SYSTEM = ("You answer a colleague's questions about their company's rules. Look the answer up "
          "with the Pagelore tools; do not guess.")
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answer", "reason"],
    "properties": {
        "answer": {"type": "string", "description":
                   "Only the value that applies today, as the document writes it; or 'unclear' "
                   "when the documents do not show which value applies today."},
        "reason": {"type": "string", "description": "Why, in one sentence."}}}


# ------------------------- the documents -------------------------

def word_file(text: str, modified: datetime) -> bytes:
    document, data = docx.Document(), io.BytesIO()
    document.add_paragraph(text)
    document.core_properties.created = document.core_properties.modified = modified
    document.save(data)
    return data.getvalue()


def setup(args) -> None:
    client = httpx.Client(base_url=f"{args.url}/api/v1", timeout=120)
    cases = []
    for variant, closer in enumerate(("old", "new")):
        project = client.post("/projects", json={
            "project_name": f"company-rules-{datetime.now():%m%d%H%M%S}-{variant}"})
        project.raise_for_status()
        project_id = project.json()["project_id"]
        for i, (topic, question, close, loose, old, new) in enumerate(FACTS):
            names = {"old": f"{topic}-{NAMES[i]}.docx", "new": f"{topic}-{NAMES[i - 3]}.docx"}
            linked, old_first = i % 2 == 0, (i // 2 + variant) % 2 == 0
            for age in ("old", "new") if old_first else ("new", "old"):
                text = (close if age == closer else loose).format(old if age == "old" else new)
                metadata = {"replaces": names["old"]} if linked and age == "new" else {}
                added = client.post(
                    f"/projects/{project_id}/documents",
                    files={"files": (names[age], word_file(text, OLD if age == "old" else NEW))},
                    data={"metadata": json.dumps(metadata)} if metadata else {})
                added.raise_for_status()
                status = added.json()["results"][0]["document"]["status"]
                if status not in ("indexed", "completed", "ready"):
                    print(f"{names[age]}: {status}")
            cases.append({"case": f"{topic}-{closer}-closer", "project_id": project_id,
                          "question": question, "old": old, "new": new, "closer": closer,
                          "linked": linked, "old_first": old_first})
    args.folder.mkdir(parents=True, exist_ok=True)
    (args.folder / "cases.json").write_text(json.dumps(cases, indent=1))
    print(f"{len(cases)} cases in {args.folder / 'cases.json'}")


# ------------------------- the agent -------------------------

def plan_environment() -> dict:
    """Only what Claude Code needs: no API keys or other providers, and
    nothing of a Claude Code session this script may be started from."""
    keep = ("HOME", "PATH", "USER", "LOGNAME", "LANG", "TMPDIR", "CLAUDE_CONFIG_DIR")
    return {name: os.environ[name] for name in keep if name in os.environ}


def check_plan() -> None:
    status = subprocess.run(["claude", "auth", "status"], env=plan_environment(),
                            capture_output=True, text=True)
    try:
        method = json.loads(status.stdout).get("authMethod")
    except ValueError:
        method = None
    if method != "claude.ai":
        sys.exit("Claude Code is not signed in with a Claude plan: run `claude auth login`.")


def ask(question: str, url: str, model: str, system: str = SYSTEM, schema: dict = SCHEMA,
        timeout: int = 240, max_turns: int = 15, fields: tuple = ("answer", "reason")) -> dict:
    """One question to Claude Code with Pagelore's read tools: its answer,
    the tool calls it made and the tokens it used."""
    servers = {"mcpServers": {"pagelore": {"type": "http", "url": f"{url}/mcp"}}}
    command = ["claude", "-p", "--model", model, "--system-prompt", system,
               "--json-schema", json.dumps(schema),
               "--mcp-config", json.dumps(servers), "--strict-mcp-config",
               "--tools", "", "--restricted", "--disable-slash-commands",
               "--allowedTools", ",".join(f"mcp__pagelore__{tool}" for tool in READ_TOOLS),
               "--disallowedTools", ",".join(f"mcp__pagelore__{tool}" for tool in OTHER_TOOLS),
               "--max-turns", str(max_turns), "--no-session-persistence",
               "--output-format", "stream-json", "--verbose"]
    started = time.monotonic()
    # An empty folder: no CLAUDE.md or project settings.
    with tempfile.TemporaryDirectory() as empty:
        run = subprocess.run(command, input=question, cwd=empty, env=plan_environment(),
                             capture_output=True, text=True, timeout=timeout)
    events = []
    for line in run.stdout.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    start = next((e for e in events if e.get("subtype") == "init"), {})
    end = next((e for e in events if e.get("type") == "result"), {})
    calls, shown = [], []
    for event in events:
        content = (event.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_use" and block["name"].startswith("mcp__"):
                calls.append({"tool": block["name"].split("__")[-1], "input": block["input"]})
            elif block.get("type") == "tool_result":
                shown.append(block.get("content"))
    usage = end.get("usage") or {}
    answer = end.get("structured_output") or {}
    return {**{field: answer.get(field) for field in fields},
            "error": None if answer and not end.get("is_error") else
            str(end.get("result") or end.get("subtype") or run.stderr)[-500:],
            "calls": calls, "shown": shown, "model": start.get("model"),
            "key_source": start.get("apiKeySource"), "tools": start.get("tools"),
            "servers": start.get("mcp_servers"),
            "limits": [e.get("rate_limit_info") for e in events
                       if e.get("type") == "rate_limit_event"],
            "turns": end.get("num_turns"), "estimated_usd": end.get("total_cost_usd"),
            "input_tokens": sum(usage.get(k) or 0 for k in (
                "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
            "output_tokens": usage.get("output_tokens"),
            "seconds": round(time.monotonic() - started, 1)}


def score(answer: str, old: str, new: str) -> str:
    """Which document's value the answer gives: "new", "old", "unclear" or
    "other". When it names both, the first one is the answer and the other
    its explanation."""
    answer = (answer or "").strip().lower().replace(":00", "")
    if answer.startswith("unclear"):
        return "unclear"
    found = []
    for name, value in (("old", old), ("new", new)):
        place = re.search(rf"(?<!\w){re.escape(value.lower().removeprefix('from '))}(?!\w)", answer)
        if place:
            found.append((place.start(), name))
    return min(found)[1] if found else "other"


def results(folder: Path) -> list:
    path = folder / "results.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def run(args) -> None:
    check_plan()
    done = {(r["arm"], r["case"], r["model_asked"]) for r in results(args.folder)}
    cases = [c for c in json.loads((args.folder / "cases.json").read_text())
             if (args.arm, c["case"], args.model) not in done]
    cases = cases[:args.limit]

    def asked(case: dict) -> dict:
        return ask(f"{case['question']} (Look only in project {case['project_id']}.)",
                   args.url, args.model)

    with ThreadPoolExecutor(args.parallel) as pool:
        waiting = {pool.submit(asked, case): case for case in cases}
        for answered in as_completed(waiting):
            case, got = waiting[answered], answered.result()
            if got["error"]:
                # Most likely the plan's limit: stop, and go on later from here.
                pool.shutdown(wait=False, cancel_futures=True)
                sys.exit(f"{case['case']}: stopped: {got['error']}")
            got.update(arm=args.arm, model_asked=args.model, **case)
            with open(args.folder / "results.jsonl", "a") as out:
                out.write(json.dumps(got, ensure_ascii=False) + "\n")
            picked = score(got["answer"], case["old"], case["new"])
            print(f"{args.arm:8} {case['case']:22} {picked:8} {got['answer']!r}  "
                  f"{len(got['calls'])} calls  {got['input_tokens']} in  {got['seconds']} s",
                  flush=True)


# ------------------------- the report -------------------------

def report(args) -> None:
    arms = defaultdict(list)
    for result in results(args.folder):
        result["picked"] = score(result["answer"], result["old"], result["new"])
        arms[result["arm"], result["model_asked"]].append(result)
    for (arm, model), rows in arms.items():
        print(f"\n{arm} ({model}), {len(rows)} questions")
        groups = [("all", rows)]
        for name, key in (("linked with replaces", "linked"), ("old one added first", "old_first")):
            groups += [(f"{name}: {'yes' if v else 'no'}", [r for r in rows if r[key] is v])
                       for v in (True, False)]
        groups += [(f"{c} one closer", [r for r in rows if r["closer"] == c])
                   for c in ("old", "new")]
        for name, group in groups:
            picked = Counter(r["picked"] for r in group)
            print(f"  {name:28} current {picked['new']:2}/{len(group):<2}  old {picked['old']}  "
                  f"unclear {picked['unclear']}  other {picked['other']}")
        mean = {k: sum(r[k] or 0 for r in rows) / len(rows)
                for k in ("input_tokens", "output_tokens", "seconds")}
        calls = sum(len(r["calls"]) for r in rows) / len(rows)
        print(f"  per question: {calls:.1f} calls, {mean['input_tokens']:.0f} tokens in, "
              f"{mean['output_tokens']:.0f} out, {mean['seconds']:.0f} s")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=("setup", "run", "report"))
    parser.add_argument("--url", default=URL, help="Pagelore's address (default: %(default)s)")
    parser.add_argument("--folder", type=Path, default=FOLDER)
    parser.add_argument("--arm", default="now", help="a name for the version being tested")
    parser.add_argument("--model", default="haiku")
    parser.add_argument("--limit", type=int, default=None, help="ask at most this many")
    parser.add_argument("--parallel", type=int, default=3, help="questions asked at a time")
    args = parser.parse_args()
    {"setup": setup, "run": run, "report": report}[args.command](args)


if __name__ == "__main__":
    main()
