# Repository Developer Agent — overview

This folder contains a small scaffold for a "Repository Developer Agent" that will be used to make, validate, and propose code changes in this repository.

Goals
- Provide a clear role for the agent.
- Provide machine- and human-readable guardrails to automatically enforce constraints.
- Provide a safe starter implementation that runs locally or in CI and refuses unsafe actions.

Files included
- policy.yaml — machine- and human-readable policy rules and required approvals.
- agent.py — a conservative Python implementation that applies guardrails, runs tests/lint, and creates branches/PRs only when checks pass.

Usage
1. Install prerequisites (Python 3.9+, Git):
   pip install PyGithub

2. Run the agent locally from the repository root. Example:
   python agent/agent.py --task "Refactor login flow" --dry-run

3. To allow automated pushing/PR creation set GITHUB_TOKEN and AUTO_PUSH=true and provide HUMAN_APPROVAL_TOKEN when making workflow changes.

Design principles
- Never push changes to main (or default) branch; always create an agent/ prefixed branch.
- Run tests + linters before committing.
- Scan for secrets and abort on detection.
- Block modifications to CI/workflow files unless explicit human approval token provided.
