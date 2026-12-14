from utils.model_config import get_target_config


def create_agent(model=None):
    config = get_target_config()

    configured_model = config["model_id"]

    if model is not None and model != configured_model:
        raise ValueError("Agent model configuration mismatch")

    provider = config["provider"]

    if provider == "anthropic":
        from agents.claude_agent import ClaudeAgent
        return ClaudeAgent(configured_model)

    if provider == "openai":
        from agents.codex_agent import CodexAgent

        return CodexAgent(
            model=configured_model,
            reasoning_effort=config.get(
                "reasoning_effort", "medium"
            )
        )

    raise ValueError(f"Unsupported provider: {provider}")
