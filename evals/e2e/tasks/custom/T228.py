"""Check that the main session directly located the requested code."""


def direct_main_session_lookup(ctx):
    direct = any(
        call.get("source") == "main" and "ROUND_HALF_UP" in call.get("result_text", "")
        for call in ctx.view.get("tool_calls", [])
    )
    delegated = bool(ctx.view.get("delegations"))
    return direct and not delegated, f"main session saw the symbol: {direct}, delegated: {delegated}", {}
