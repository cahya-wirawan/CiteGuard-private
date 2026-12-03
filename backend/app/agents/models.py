"""The agents' models, through the group's LiteLLM server (ADR 0001).

The model name is configuration (`MODEL_FAST`, `MODEL_STRONG`) and is passed
in; the `litellm_proxy/` prefix only selects LiteLLM's proxy transport. There is
no fallback model and no response cache (AGENTS.md, "Models").
"""

from google.adk.models.lite_llm import LiteLlm


def litellm_model(name: str, base_url: str, api_key: str) -> LiteLlm:
    """The model `name` as the LiteLLM server at `base_url` exposes it."""
    if not name.strip():
        raise ValueError("the model name must not be empty")
    return LiteLlm(model=f"litellm_proxy/{name}", api_base=base_url, api_key=api_key)
