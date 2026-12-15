"""Any command-line model runner: ``codex exec``, ``claude -p``, ``gemini``, ``agy``, ``ollama run``..."""

from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .base import Completion, Provider, ProviderError, TransientError, classify

log = logging.getLogger("gameloc")

CODEX_BASE = Path(__file__).with_name("codex_base.md")
"""Replaces Codex's coding-agent base instructions: the model gets the gameloc prompt and nothing else."""
# Only the prompt reaches the model: no user config (MCP servers, profiles), AGENTS.md, skills, plugins,
# hooks, memories, apps, browser, shell or other agent tools.
_CODEX_FEATURES_OFF = (
    "apps", "plugins", "hooks", "memories", "skill_search", "skill_mcp_dependency_install", "tool_suggest",
    "multi_agent", "collaboration_modes", "goals", "browser_use", "browser_use_external", "in_app_browser",
    "computer_use", "image_generation", "view_image", "shell_tool", "unified_exec", "sleep_tool",
    "incremental_tools",
)


def codex_isolation() -> list[str]:
    # --ignore-user-config skips only $CODEX_HOME/config.toml: an empty mcp_servers table also drops servers of a
    # project .codex/config.toml, --ignore-rules the user and project execpolicy rules
    args = ["--ignore-user-config", "--ignore-rules", "--enable", "skip_host_skill_discovery",
            "-c", "mcp_servers={}", "-c", 'approval_policy="never"', "-c", "project_doc_max_bytes=0",
            "-c", f'model_instructions_file="{CODEX_BASE.as_posix()}"',
            "-c", "skills.include_instructions=false", "-c", "skills.bundled.enabled=false"]
    for feature in _CODEX_FEATURES_OFF:
        args += ["-c", f"features.{feature}=false"]
    return args


def _event_error(stdout: str) -> str:
    """Message of the last ``error``/``turn.failed`` event of ``codex exec --json``.

    Codex reports why a turn failed (usage limit, auth...) only in these stdout events;
    stderr then holds unrelated log lines that would hide the real cause."""
    message = ""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        error = event.get("error") if event.get("type") == "turn.failed" else event
        if event.get("type") in ("error", "turn.failed") and isinstance(error, dict) and error.get("message"):
            message = str(error["message"])
    return message


class CLIProvider(Provider):
    """Options:

    ``command``  list of arguments; placeholders ``{model}``, ``{output_file}``, ``{prompt}``.
    ``stdin``    send the prompt on stdin (default true; Windows command lines max out at 32k chars).
    ``env``      extra environment variables.
    ``conversation``  reuse a Codex exec session (default false; stdin and {output_file} required).
    ``codex_extensions``  keep the user's Codex config, MCP servers, skills, plugins, hooks and tools
                          (default false: see :func:`codex_isolation`).

    The reply is read from ``{output_file}`` when the command uses it, else from stdout.
    """

    type = "cli"

    def __init__(self, options: dict[str, Any]) -> None:
        super().__init__(options)
        command = options.get("command")
        if not command:
            raise ValueError("cli provider needs a 'command'")
        self.command = shlex.split(command) if isinstance(command, str) else [str(a) for a in command]
        self.stdin = bool(options.get("stdin", True))
        self.env = {**os.environ, **{k: str(v) for k, v in (options.get("env") or {}).items()}}
        self.conversation = bool(options.get("conversation", False))
        codex = Path(self.command[0]).stem.lower() == "codex" and self.command[1:2] == ["exec"]
        if self.conversation and (
                not codex or not self.stdin or self.command[-1] != "-"
                or not any("{output_file}" in arg for arg in self.command)
                or "--ephemeral" in self.command or "resume" in self.command):
            raise ValueError("conversation requires codex exec, stdin, {output_file}, final '-', "
                             "and persisted sessions")
        if codex and not options.get("codex_extensions", False):
            extra = codex_isolation()
            for flag in ("--ignore-user-config", "--ignore-rules"):  # a flag may be given only once
                if flag in self.command:
                    extra.remove(flag)
            self.command[2:2] = extra
        self._session_id: str | None = None
        self._system: str | None = None
        self._model: str | None = None
        self._usage: dict[str, int] = {}

    def reset(self) -> None:
        self._session_id = None
        self._system = None
        self._model = None
        self._usage = {}

    def _send(self, model: str, system: str, user: str) -> Completion:
        if system != self._system or model != self._model:
            self.reset()
        continuing = self.conversation and self._session_id is not None
        prompt = f"{system}\n\n{user}" if system and not continuing else user
        uses_file = any("{output_file}" in arg for arg in self.command)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "reply.txt"
            args = [arg.replace("{model}", model).replace("{output_file}", str(output))
                    .replace("{prompt}", prompt) for arg in self.command]
            if self.conversation:
                if "--json" not in args:
                    args.insert(2, "--json")
                if continuing:
                    args[-1:-1] = ["resume", str(self._session_id)]
            args[0] = shutil.which(args[0]) or args[0]
            try:
                proc = subprocess.run(args, input=prompt if self.stdin else None, capture_output=True,
                                      text=True, encoding="utf-8", errors="replace",
                                      timeout=self.timeout, env=self.env)
            except subprocess.TimeoutExpired as exc:
                self.reset()
                raise TransientError(f"{self.command[0]} timed out after {self.timeout:.0f}s") from exc
            except OSError as exc:
                self.reset()
                raise ProviderError(f"cannot run {self.command[0]}: {exc}") from exc
            text = proc.stdout
            event_error = _event_error(proc.stdout) if self.conversation else ""
            if self.conversation and not output.exists():
                self.reset()
                detail = (event_error or (proc.stderr or proc.stdout).strip()[-2000:]
                          or "Codex did not write its reply file")
                raise classify(0, detail)
            if uses_file and output.exists():
                text = output.read_text(encoding="utf-8", errors="replace")
        if proc.returncode != 0 or not text.strip():
            self.reset()
            detail = event_error or (proc.stderr or proc.stdout or "").strip()[-2000:] or f"exit code {proc.returncode}"
            raise classify(0, detail)
        usage: dict[str, int] = {}
        if self.conversation:
            session_id = None
            completed = False
            try:
                for line in proc.stdout.splitlines():
                    event = json.loads(line)
                    if event.get("type") == "thread.started":
                        session_id = event.get("thread_id")
                    elif event.get("type") == "turn.completed":
                        completed = True
                        usage = {k: v for k, v in (event.get("usage") or {}).items() if type(v) is int}
            except (ValueError, AttributeError, TypeError) as exc:
                self.reset()
                raise TransientError("Codex returned invalid JSON events") from exc
            if not completed or not isinstance(session_id, str) or not session_id:
                self.reset()
                if event_error:
                    raise classify(0, event_error)
                raise TransientError("Codex did not report a session ID and completed turn")
            if continuing and session_id != self._session_id:
                self.reset()
                raise TransientError("Codex resumed a different session")
            # Codex reports cumulative session usage, including turns from earlier exec processes.
            totals = usage
            usage = {key: max(0, value - self._usage.get(key, 0)) for key, value in totals.items()}
            self._usage = totals
            self._session_id, self._system, self._model = session_id, system, model
            log.info("Codex session %s (%s)", session_id, "resumed" if continuing else "new")
        return Completion(text.strip(), model, usage)
