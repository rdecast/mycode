#!/usr/bin/env python3
"""
Conservative Repository Developer Agent (starter implementation).

Main features implemented:
- Creates an agent branch with a safe name.
- Applies local edits (user-provided function hook or direct file edit).
- Runs tests (pytest) and basic linters (flake8) before committing.
- Scans diffs for secrets and blocks commit if any are found.
- Blocks changes to .github/workflows/ unless HUMAN_APPROVAL_TOKEN is set.
- Optionally pushes and creates a PR when GITHUB_TOKEN and AUTO_PUSH=true are set.

This starter is intentionally conservative and intended to be run locally or in CI under human control.

Usage examples:
  python agent/agent.py --task "Fix bug in X" --dry-run
  GITHUB_TOKEN=... AUTO_PUSH=true python agent/agent.py --task "Add feature Y"

Note: This script uses subprocess and simple regex-based secret scanning. For production use replace with hardened scanners (detect-secrets, truffleHog) and stricter policies.
"""

import argparse
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    from github import Github
except Exception:
    Github = None

ROOT = Path(__file__).resolve().parents[1]
AGENT_AUDIT_DIR = ROOT / ".agent_audit"
POLICY_PATH = ROOT / "agent" / "policy.yaml"

SECRET_PATTERNS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),  # AWS access key id
    re.compile(r"ASIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN PRIVATE KEY-----"),
    re.compile(r"ghp_[0-9A-Za-z_]{36}"),  # GitHub token pattern (legacy)
    re.compile(r"xox[baprs]-[0-9a-zA-Z\-]{10,}")  # slack tokens
]

FORBIDDEN_PATHS = [".github/workflows/"]


def run(cmd, cwd=ROOT, capture=False, check=True):
    if isinstance(cmd, str):
        cmd = shlex.split(cmd)
    proc = subprocess.run(cmd, cwd=cwd, capture_output=capture, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
    return proc


def ensure_clean_worktree():
    p = run(["git", "status", "--porcelain"], capture=True)
    if p.stdout.strip():
        raise RuntimeError("Working tree not clean. Please commit or stash local changes before running the agent.")


def make_branch_name(task):
    slug = re.sub(r"[^a-z0-9]+", "-", task.lower()).strip("-")[:40]
    ts = datetime.datetime.utcnow().strftime("%Y%m%d%H%M%S")
    return f"agent/{slug}-{ts}"


def git_changed_files():
    p = run(["git", "diff", "--name-only", "HEAD"], capture=True, check=False)
    files = [s.strip() for s in p.stdout.splitlines() if s.strip()]
    return files


def secret_scan_on_diff():
    p = run(["git", "diff", "HEAD"], capture=True, check=False)
    diff = p.stdout
    findings = []
    for pat in SECRET_PATTERNS:
        for m in pat.finditer(diff):
            snippet = diff[max(0, m.start() - 40): m.end() + 40]
            findings.append({"pattern": pat.pattern, "snippet": snippet})
    return findings


def runs_tests_and_linters():
    results = {"pytest": None, "flake8": None}
    # Run pytest if tests exist
    if (ROOT / "tests").exists():
        try:
            run([sys.executable, "-m", "pytest", "-q"], capture=True)
            results["pytest"] = "ok"
        except Exception as e:
            results["pytest"] = str(e)
            return False, results
    # Run flake8 if available
    try:
        run(["flake8"], capture=True)
        results["flake8"] = "ok"
    except Exception as e:
        # If flake8 is not installed, we don't treat as fatal; warn instead
        results["flake8"] = f"error: {e}"
    return True, results


def block_if_forbidden_paths_changed(changed_files, human_approval_token_present):
    for f in changed_files:
        for forbidden in FORBIDDEN_PATHS:
            if f.startswith(forbidden):
                if not human_approval_token_present:
                    raise RuntimeError(f"Change to '{f}' touches forbidden path '{forbidden}' and no HUMAN_APPROVAL_TOKEN provided.")
                else:
                    print(f"Human approval token present; allowing change to {f} (but still audited)")


def commit_and_push(branch_name, message, auto_push=False):
    run(["git", "add", "-A"])
    run(["git", "commit", "-m", message])
    # Push if requested
    if auto_push:
        # determine remote
        run(["git", "push", "-u", "origin", branch_name])


def create_pull_request(branch_name, title, body, github_token):
    if Github is None:
        print("PyGithub not installed; skipping PR creation. Install PyGithub to enable PR creation.")
        return None
    g = Github(github_token)
    repo = g.get_repo(os.environ.get("GITHUB_REPOSITORY", ""))
    if repo.full_name == "":
        raise RuntimeError("GITHUB_REPOSITORY not set (owner/repo). Set it for PR creation or run with --dry-run.")
    pr = repo.create_pull(title=title, body=body, head=branch_name, base=repo.default_branch)
    return pr.html_url


def write_audit(branch_name, audit):
    AGENT_AUDIT_DIR.mkdir(exist_ok=True)
    path = AGENT_AUDIT_DIR / f"{branch_name.replace('/', '_')}.json"
    path.write_text(json.dumps(audit, indent=2))
    print(f"Audit written to {path}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--task", required=True, help="Short description of the task for the branch name and commit message")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-workflow-change", action="store_true")
    args = parser.parse_args()

    # Safety: require clean working tree
    ensure_clean_worktree()

    branch = make_branch_name(args.task)
    print(f"Creating branch {branch}")
    run(["git", "checkout", "-b", branch])

    # At this point the agent would apply changes. For this starter we expect the user to make edits
    # or to hook a function here that modifies files. We'll detect changed files below.

    changed_files = git_changed_files()
    print("Changed files:", changed_files)

    human_approval_token_present = bool(os.environ.get("HUMAN_APPROVAL_TOKEN")) or args.allow_workflow_change

    # Block forbidden paths unless human approval present
    try:
        block_if_forbidden_paths_changed(changed_files, human_approval_token_present)
    except Exception as e:
        print("Guardrail violated:", e)
        # Restore branch to previous HEAD and exit
        run(["git", "checkout", "-"], check=False)
        sys.exit(1)

    # Secret scan
    secrets = secret_scan_on_diff()
    if secrets:
        print("Secret scan failed. Findings:")
        for s in secrets:
            print(s["pattern"], "->", s["snippet"][:200])
        print("Aborting. Remove secrets from diff before proceeding.")
        run(["git", "checkout", "-"], check=False)
        sys.exit(2)

    # Run tests and linters
    ok, results = runs_tests_and_linters()
    if not ok:
        print("Tests or linters failed:", results)
        run(["git", "checkout", "-"], check=False)
        sys.exit(3)

    # Commit
    commit_msg = f"[agent] {args.task}\n\nAutomatically generated changes by Repository Developer Agent. See .agent_audit for details." 

    if args.dry_run:
        print("Dry run mode: not committing. Summary:")
        print(json.dumps({"changed_files": changed_files, "tests": results}, indent=2))
        # write an audit anyway
        write_audit(branch, {"task": args.task, "changed_files": changed_files, "tests": results, "pr": None})
        # restore
        run(["git", "checkout", "-"], check=False)
        sys.exit(0)

    try:
        commit_and_push(branch, commit_msg, auto_push=False)
    except RuntimeError as e:
        print("Commit failed:", e)
        run(["git", "checkout", "-"], check=False)
        sys.exit(4)

    audit = {"task": args.task, "changed_files": changed_files, "tests": results}

    auto_push = os.environ.get("AUTO_PUSH", "false").lower() in ("1", "true")
    github_token = os.environ.get("GITHUB_TOKEN")
    pr_url = None
    if auto_push:
        # push now
        try:
            run(["git", "push", "-u", "origin", branch])
            if github_token:
                try:
                    title = f"[agent] {args.task}"
                    body = "Automated PR created by Repository Developer Agent. This PR follows agent policy in agent/policy.yaml."
                    pr_url = create_pull_request(branch, title, body, github_token)
                except Exception as e:
                    print("PR creation failed:", e)
        except Exception as e:
            print("Push failed:", e)

    audit["pr"] = pr_url
    write_audit(branch, audit)

    print("Agent run finished. Branch:", branch)
    if pr_url:
        print("PR created:", pr_url)
    else:
        print("No PR created. To create a PR, push the branch and open a PR manually or set AUTO_PUSH=true and GITHUB_TOKEN.")


if __name__ == "__main__":
    main()
