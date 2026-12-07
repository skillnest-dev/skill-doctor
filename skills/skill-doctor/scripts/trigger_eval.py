#!/usr/bin/env python3
"""skill-doctor trigger eval: measure whether Claude actually loads a skill for real prompts.

For every test prompt it starts a fresh, headless Claude Code session (`claude -p`) in a
temporary project that contains only this skill, and watches the session's event stream
for the moment Claude decides to load it (a Skill tool call naming it, or a Read of its
SKILL.md). The session is stopped as soon as that first decision is visible, so each
prompt costs one short model turn.

Use it to compare a skill's current description with a rewritten one on the same prompts:
    python3 trigger_eval.py SKILL_FOLDER --evals evals.json
    python3 trigger_eval.py SKILL_FOLDER --evals evals.json --description "new text..."

evals.json is a list of {"prompt": "...", "should_trigger": true|false}. Include near
misses (requests that sound related but belong to another tool) as should_trigger: false.

Requires the `claude` CLI, signed in. Each prompt runs one headless session, which uses
the account's normal Claude Code usage. Standard library only. Never edits the skill.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def find_skill_md(folder: Path) -> Path:
    for name in ("SKILL.md", "skill.md"):
        if (folder / name).exists():
            return folder / name
    raise SystemExit(f"No SKILL.md in {folder}")


def skill_name(md_text: str, folder: Path) -> str:
    m = re.search(r"^name:\s*['\"]?([^'\"\n]+)", md_text, re.M)
    return (m.group(1).strip() if m else folder.name)


def with_description(md_text: str, desc: str) -> str:
    """Replace the frontmatter description (single-line or folded block) with `desc`."""
    m = re.match(r"(\s*---\n)(.*?)(\n---\n?)(.*)", md_text, re.S)
    if not m:
        raise SystemExit("SKILL.md has no frontmatter to put the description in")
    lines, out, skip = m.group(2).split("\n"), [], False
    for line in lines:
        if re.match(r"^description:", line):
            out.append("description: " + json.dumps(desc, ensure_ascii=False))
            skip = True
            continue
        if skip and (line.startswith((" ", "\t")) or not line.strip()):
            continue
        skip = False
        out.append(line)
    if not any(l.startswith("description:") for l in out):
        out.append("description: " + json.dumps(desc, ensure_ascii=False))
    return m.group(1) + "\n".join(out) + m.group(3) + m.group(4)


def loaded(event: dict, name: str) -> bool | None:
    """True if this stream event shows the skill being loaded, None otherwise."""
    if event.get("type") != "assistant":
        return None
    content = (event.get("message") or {}).get("content") or []
    for block in content:
        if block.get("type") == "tool_use":
            inp = block.get("input") or {}
            tool = block.get("name", "")
            target = str(inp.get("skill") or inp.get("command") or inp.get("name") or "")
            path = str(inp.get("file_path") or inp.get("path") or "")
            if tool == "Skill" and target.split(":")[-1].strip().lstrip("/") == name:
                return True
            if tool in ("Read", "View") and path.replace("\\", "/").endswith(f"/{name}/SKILL.md"):
                return True
            # Other tools (Glob, Bash, ToolSearch...) don't settle it: Claude often looks
            # around first and loads the skill afterwards. Only the end of the session does.
    return None


# No --allowedTools: in a headless session unapproved tools are simply denied, and the
# Skill tool needs no approval. (Restricting tools was seen to hide project skills.)
EVAL_FLAGS = ["--max-turns", "4"]


def project_root() -> Path:
    """Folder whose .claude/skills a session started here loads: the git root, else cwd."""
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.cwd()


class Staged:
    """Put the skill (with the description under test) where Claude Code loads project
    skills, and put everything back afterwards."""

    def __init__(self, skill_dir: Path, md_text: str, name: str):
        self.root = project_root()
        self.dest = self.root / ".claude" / "skills" / name
        self.skill_dir, self.md_text = skill_dir, md_text
        self.backup: str | None = None
        self.created = False

    def __enter__(self):
        if self.dest.exists() and self.dest.resolve() != self.skill_dir.resolve():
            raise SystemExit(f"{self.dest} already exists and is a different skill. Run from another folder "
                             f"(one you trust in Claude Code) or remove it first.")
        if self.dest.exists():  # testing a skill that already lives here: swap SKILL.md only
            md = self.dest / "SKILL.md"
            self.backup = md.read_text(encoding="utf-8")
            md.write_text(self.md_text, encoding="utf-8")
        else:
            shutil.copytree(self.skill_dir, self.dest, ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"))
            # Case-sensitive check: on macOS "skill.md" and "SKILL.md" are the same file, so a
            # plain exists() would make us delete the SKILL.md we just wrote.
            for f in list(self.dest.iterdir()):
                if f.name.lower() == "skill.md" and f.name != "SKILL.md":
                    f.unlink()
            (self.dest / "SKILL.md").write_text(self.md_text, encoding="utf-8")
            self.created = True
        return self

    def __exit__(self, *exc):
        if self.created:
            shutil.rmtree(self.dest, ignore_errors=True)
            for d in (self.dest.parent, self.dest.parent.parent):  # drop empty .claude/skills, .claude we made
                try:
                    d.rmdir()
                except OSError:
                    break
        elif self.backup is not None:
            (self.dest / "SKILL.md").write_text(self.backup, encoding="utf-8")


def init_skills(root: Path, timeout: int = 40, extra: list[str] | None = None) -> list[str] | None:
    """Start a headless session, read the init event (sent before any model call, so it
    costs no usage) and stop. Returns the skill names the session loaded."""
    proc = subprocess.Popen(["claude", "-p", "probe", "--output-format", "stream-json", "--verbose", "--max-turns", "1"] + (extra or []),
                            cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    t = threading.Timer(timeout, proc.kill)
    t.start()
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            if line.startswith("{"):
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "system" and ev.get("subtype") == "init":
                    return [str(x).split(":")[-1] for x in ev.get("skills") or []]
        return None
    finally:
        t.cancel()
        proc.kill()
        proc.wait(timeout=10)


def probe(skill_dir: Path, md_text: str, name: str) -> dict:
    """Find out where (and in what form) this Claude Code install picks up the skill."""
    root = project_root()
    base = root / ".claude" / "skills"
    out: dict = {"project_root": str(root)}
    fm_short = re.sub(r"^description:.*?(?=^\w[\w-]*:|\Z)", "description: Probe skill. Use when the user says zzprobe.\n",
                      md_text.split("\n---", 1)[0], flags=re.S | re.M) + "\n---" + md_text.split("\n---", 1)[1] if "\n---" in md_text else md_text
    trials = [("full_copy", True, md_text), ("skill_md_only", False, md_text), ("short_description", False, fm_short)]
    for label, full, text in trials:
        dest = base / name
        if dest.exists():
            out[label] = "skipped: folder already exists"
            continue
        try:
            if full:
                shutil.copytree(skill_dir, dest, ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"))
            else:
                dest.mkdir(parents=True)
            (dest / "SKILL.md").write_text(text, encoding="utf-8")
            seen = init_skills(root)
            out[label] = None if seen is None else (name in seen)
            if label == "full_copy":
                for flag_label, extra in (("with_allowed_tools", ["--allowedTools", "Skill", "Read"]),
                                          ("with_model_sonnet", ["--model", "sonnet"]),
                                          ("eval_command_now", EVAL_FLAGS)):
                    seen2 = init_skills(root, extra=extra)
                    out[flag_label] = None if seen2 is None else (name in seen2)
        finally:
            shutil.rmtree(dest, ignore_errors=True)
    for d in (base, base.parent):
        try:
            d.rmdir()
        except OSError:
            break
    return out


def run_one(root: Path, name: str, prompt: str, model: str | None, timeout: int, trace: str | None = None) -> dict:
    if True:
        cmd = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose"] + EVAL_FLAGS
        if model:
            cmd += ["--model", model]
        start = time.time()
        errf = tempfile.TemporaryFile(mode="w+")
        proc = subprocess.Popen(cmd, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errf, text=True)
        watchdog = threading.Timer(timeout, proc.kill)  # a silent session must not hang the run
        watchdog.start()
        result, error = None, None
        try:
            tr = open(Path(trace) / (re.sub(r"[^a-z0-9]+", "-", prompt.lower())[:50] + ".jsonl"), "a") if trace else None
            for line in proc.stdout:  # type: ignore[union-attr]
                if tr:
                    tr.write(line)
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "system" and ev.get("subtype") == "init":
                    names = [str(x).split(":")[-1] for x in (ev.get("skills") or [])]
                    if ev.get("skills") is not None and name not in names:
                        error = "skill not visible to Claude in this session"
                        break
                    continue
                if ev.get("type") == "system" and ev.get("subtype") == "api_retry":
                    if ev.get("error_status") == 429 or ev.get("error") == "rate_limit":
                        if int(ev.get("attempt") or 0) >= 2:
                            error = "rate_limited"
                            break
                    elif int(ev.get("attempt") or 0) >= 4:
                        error = f"api_error {ev.get('error_status') or ev.get('error')}"
                        break
                    continue
                if ev.get("type") == "result":
                    if ev.get("subtype") not in (None, "success", "error_max_turns") or (ev.get("is_error") and ev.get("subtype") != "error_max_turns"):
                        error = str(ev.get("result") or ev.get("subtype") or "error")[:200]
                    else:
                        result = False  # the session ended without loading the skill
                    break
                d = loaded(ev, name)
                if d is not None:
                    result = d
                    break
        finally:
            if trace and tr:
                tr.close()
            watchdog.cancel()
            proc.kill()
            proc.wait(timeout=10)
        if result is None and error is None:
            errf.seek(0)
            err = errf.read()[-300:].strip()
            error = "timeout" if time.time() - start >= timeout - 1 else (err or "no decision seen")
        errf.close()
        secs = round(time.time() - start, 1)
        mark = "error: " + str(error)[:80] if error else ("loaded" if result else "not loaded")
        print(f"[{secs:>5}s] {mark:<14} {prompt[:70]}", file=sys.stderr, flush=True)
        return {"prompt": prompt, "triggered": result, "error": error, "seconds": secs}


def main() -> int:
    ap = argparse.ArgumentParser(description="Measure whether Claude Code loads a skill for given prompts.")
    ap.add_argument("skill")
    ap.add_argument("--evals", required=True, help='JSON list of {"prompt": str, "should_trigger": bool}')
    ap.add_argument("--description", help="test this description instead of the one in SKILL.md (file is not changed)")
    ap.add_argument("--runs", type=int, default=1, help="runs per prompt (results vary run to run; 3 gives a steadier rate)")
    ap.add_argument("--workers", type=int, default=2, help="parallel sessions (keep low to stay under usage limits)")
    ap.add_argument("--model")
    ap.add_argument("--probe", action="store_true", help="only check where Claude Code loads the skill from (uses no model calls)")
    ap.add_argument("--trace", help="folder to save each session's raw event stream (for debugging)")
    ap.add_argument("--timeout", type=int, default=90, help="seconds before a silent session is stopped")
    a = ap.parse_args()

    if not shutil.which("claude"):
        print(json.dumps({"error": "The claude CLI was not found. Install Claude Code and sign in, then rerun."}))
        return 2
    folder = Path(a.skill).expanduser().resolve()
    md = find_skill_md(folder)
    text = md.read_text(encoding="utf-8", errors="replace")
    if a.description:
        text = with_description(text, a.description)
    name = skill_name(text, folder)
    if a.probe:
        print(json.dumps(probe(folder, text, name), ensure_ascii=False, indent=1))
        return 0
    if a.trace:
        Path(a.trace).mkdir(parents=True, exist_ok=True)
    evals = json.loads(Path(a.evals).read_text(encoding="utf-8"))
    jobs = [(e["prompt"], bool(e["should_trigger"])) for e in evals for _ in range(max(1, a.runs))]

    print(f"Testing {name}: {len(jobs)} headless session(s), up to {a.timeout}s each...", file=sys.stderr, flush=True)
    with Staged(folder, text, name) as st, ThreadPoolExecutor(max_workers=max(1, min(a.workers, 8))) as ex:
        results = list(ex.map(lambda j: {**run_one(st.root, name, j[0], a.model, a.timeout, a.trace), "should_trigger": j[1]}, jobs))

    per: dict[str, dict] = {}
    for r in results:
        p = per.setdefault(r["prompt"], {"prompt": r["prompt"], "should_trigger": r["should_trigger"], "hits": 0, "runs": 0, "errors": 0})
        if r["error"] or r["triggered"] is None:
            p["errors"] += 1
            p["last_error"] = r["error"]
            continue
        p["runs"] += 1
        p["hits"] += int(bool(r["triggered"]))
    rows = list(per.values())
    for p in rows:
        p["rate"] = round(p["hits"] / p["runs"], 2) if p["runs"] else None
        p["pass"] = None if p["rate"] is None else (p["rate"] >= 0.5) == p["should_trigger"]
    pos = [p for p in rows if p["should_trigger"] and p["rate"] is not None]
    neg = [p for p in rows if not p["should_trigger"] and p["rate"] is not None]
    summary = {
        "skill": name,
        "description_tested": "override" if a.description else "SKILL.md",
        "recall": round(sum(p["rate"] for p in pos) / len(pos), 2) if pos else None,
        "false_trigger_rate": round(sum(p["rate"] for p in neg) / len(neg), 2) if neg else None,
        "passed": sum(1 for p in rows if p["pass"]), "scored": sum(1 for p in rows if p["pass"] is not None),
        "errors": sum(p["errors"] for p in rows),
    }
    if any(p.get("last_error") == "rate_limited" for p in rows):
        summary["note"] = ("Claude returned 429 (usage or rate limit) for some sessions. Those prompts are not scored. "
                           "Wait until the limit resets, then rerun with --workers 1.")
    print(json.dumps({"summary": summary, "prompts": rows}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
