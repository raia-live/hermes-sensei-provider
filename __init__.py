"""Sensei as a model provider for Hermes Agent.

Sensei is served at an OpenAI-compatible address, so the profile is small.
What it adds to a plain custom endpoint is three things Sensei reads on every
request:

* ``x-senselab-client: hermes`` names the agent, so the calls are shown as
  Hermes on the Sessions page and can be picked in a routing rule.
* ``x-senselab-session-id`` carries Hermes' own conversation key, so the
  calls of one conversation are kept together.
* ``x-senselab-attended`` says whether a person is writing the asks
  (``yes``) or the agent is working for a job, a board or another agent
  (``no``). It is left out when Hermes does not say either way.

The plugin registers no tools and no hooks, reads no files and starts
nothing in the background. It only shapes the requests Hermes sends to
Sensei.
"""

from __future__ import annotations

import os
from typing import Any

from providers import register_provider
from providers.base import LazyHeaders, ProviderProfile

CLIENT_HEADER = "x-senselab-client"
SESSION_HEADER = "x-senselab-session-id"
ATTENDED_HEADER = "x-senselab-attended"

# Hermes' labels for a chat a person opened in one of its own clients.
_PERSON_SOURCES = frozenset({"cli", "tui", "gui", "desktop", "acp"})
# Surfaces that are not a person's chat: Hermes' local clients are told apart
# by the label above, and the rest are programs calling in.
_NOT_A_CHAT = frozenset({
    "", "api_server", "cli", "codex", "desktop", "gateway", "kanban", "local",
    "msgraph_webhook", "tool", "tui", "webhook",
})
# Surfaces Hermes itself treats as having no person on the other end.
_UNATTENDED_SURFACES = frozenset({"webhook", "msgraph_webhook"})
_TRUE = frozenset({"1", "true", "yes", "on"})
# The effort names an OpenAI-compatible address takes; Hermes' strongest
# setting ("ultra") is sent as the strongest of these.
_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def _user_agent() -> str:
    """``HermesAgent/<release>``. Read when a request is built, not at import:
    a source checkout works the release out from git."""
    try:
        from hermes_cli.version_info import hermes_user_agent

        return hermes_user_agent("HermesAgent")
    except Exception:
        return "HermesAgent"


def _session_env(name: str) -> str:
    """A session value Hermes binds for the running turn, falling back to the
    process environment the way Hermes' own readers do."""
    try:
        from gateway.session_context import get_session_env

        return str(get_session_env(name, "") or "").strip()
    except Exception:
        return os.environ.get(name, "").strip()


def _in_child() -> bool:
    try:
        from hermes_cli.plugin_session import in_delegated_child

        return bool(in_delegated_child())
    except Exception:
        return False


def _fork() -> str:
    """Hermes' label for a fork it runs beside a turn (``background_review``,
    ``side_question``, a plugin's own), ``""`` in the turn itself."""
    try:
        from hermes_cli.plugin_session import fork_origin

        return str(fork_origin() or "")
    except Exception:
        return ""


def _source() -> str:
    """The label a session was opened with (``cli``, ``tui``, ``gui``,
    ``acp``, ``oneshot``, ``tool``), ``""`` when Hermes bound none."""
    try:
        from hermes_cli.plugin_session import session_source

        return str(session_source() or "").strip().lower()
    except Exception:
        return ""


def _in_cron() -> bool:
    try:
        from cron.execution_identity import current_cron_execution

        if current_cron_execution() is not None:
            return True
    except Exception:
        pass
    return _session_env("HERMES_CRON_SESSION").lower() in _TRUE


def attended() -> str:
    """``"no"`` when Hermes says the agent is working without a person,
    ``"yes"`` when it says a person is writing the asks, ``""`` when it says
    neither (a one-shot run, a call through Hermes' API server, Hermes used
    as a library). Sensei then goes by what the request itself shows."""
    if _in_cron():
        return "no"
    if _in_child():
        return "no"
    fork = _fork()
    if fork and fork != "side_question":
        # A background review or a plugin's own fork: Hermes wrote the ask.
        return "no"
    if os.environ.get("HERMES_KANBAN_TASK", "").strip():
        return "no"
    surface = _session_env("HERMES_SESSION_PLATFORM").lower()
    if surface in _UNATTENDED_SURFACES:
        return "no"
    source = _source()
    if source in ("oneshot", "tool") or _session_env("HERMES_SINGLE_QUERY_SESSION") == "1":
        return ""
    if source in _PERSON_SOURCES:
        return "yes"
    if surface not in _NOT_A_CHAT:
        # A messaging chat (Telegram, Discord and the like).
        return "yes"
    if _session_env("HERMES_SESSION_SOURCE").lower() in _PERSON_SOURCES:
        return "yes"
    if not source and os.environ.get("HERMES_INTERACTIVE", "").strip().lower() in _TRUE:
        # The terminal chat running in its own process.
        return "yes"
    return ""


def session_key(session_id: str | None = None) -> str:
    """The conversation key Hermes uses to keep a conversation's calls on one
    backend: the same value a custom endpoint gets from
    ``session_affinity_header``."""
    try:
        from agent.opencode_affinity import resolve_affinity_key

        return str(resolve_affinity_key(session_id) or "")
    except Exception:
        return str(session_id or "")


def _effort(reasoning_config: Any) -> str:
    """The top-level ``reasoning_effort`` for a Hermes reasoning setting, or
    ``""`` to leave the field off. Same mapping as a custom endpoint."""
    if not isinstance(reasoning_config, dict) or not reasoning_config:
        return ""
    effort = str(reasoning_config.get("effort") or "").strip().lower()
    if effort == "none" or reasoning_config.get("enabled", True) is False:
        return "none"
    if not effort:
        return ""
    try:
        from agent.reasoning_effort import clamp_effort

        return str(clamp_effort(effort, _EFFORTS) or "")
    except Exception:
        return effort if effort in _EFFORTS else "max"


class SenseiProfile(ProviderProfile):
    """Sensei: one model, named ``Sensei``, on SenseLab's address."""

    def default_reasoning_config(self, model: str | None = None) -> dict | None:
        # With no effort set in Hermes, ask for medium rather than leaving the
        # choice to the endpoint, as Hermes does for a custom endpoint.
        return {"enabled": True, "effort": "medium"}

    def build_api_kwargs_extras(
        self, *, reasoning_config: dict | None = None, session_id: str | None = None, **context: Any
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        top_level: dict[str, Any] = {}
        effort = _effort(reasoning_config)
        if effort:
            top_level["reasoning_effort"] = effort
        headers: dict[str, str] = {}
        key = session_key(session_id)
        if key:
            headers[SESSION_HEADER] = key
        who = attended()
        if who:
            headers[ATTENDED_HEADER] = who
        if headers:
            top_level["extra_headers"] = headers
        return {}, top_level


sensei = SenseiProfile(
    name="sensei",
    aliases=("senselab",),
    display_name="Sensei",
    description="Sensei by SenseLab (a model that learns from your work)",
    signup_url="https://sense-lab.ai",
    env_vars=("SENSELAB_API_KEY", "SENSEI_BASE_URL"),
    base_url="https://models.sense-lab.ai/v1",
    default_headers=LazyHeaders({"User-Agent": _user_agent, CLIENT_HEADER: "hermes"}),
    fallback_models=("Sensei",),
    # Empty on purpose: titles, summaries and the other side calls stay on
    # Sensei instead of going to a second model.
    default_aux_model="",
)

register_provider(sensei)
