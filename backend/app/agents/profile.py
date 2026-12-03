"""The ablation profile an agent was built for (docs/EVALUATION.md, "Ablations").

Tool lists and the output schema are fixed when an agent is built, so the audit
worker builds the agents of a run for the run's profile. `check_profile` stops
an agent built for one profile from running in a session of another: the
benchmark would otherwise report one configuration under the other's name.
"""

from collections.abc import Mapping
from typing import Any

from citeguard_contracts import AblationProfile
from citeguard_contracts.ablation import parse_profile
from google.adk.sessions.state import State

from app.pipeline.state import ABLATION_PROFILE


class ProfileMismatchError(RuntimeError):
    """The session's ablation profile is not the one the agent was built for."""


def check_profile(state: State | Mapping[str, Any], built_for: AblationProfile, agent: str) -> None:
    session = parse_profile(state.get(ABLATION_PROFILE))
    if session != built_for:
        raise ProfileMismatchError(
            f"{agent} was built for the {built_for.value!r} profile, "
            f"but the session runs {session.value!r}"
        )
