"""startup_settings -- a safety setting nobody can read stops the start.

A program that reads a misspelt setting as "off" runs without the check its
operator believes is on, and nothing shows it. So a start asks here first.
"""
import os

#: What FORTRESS_ENV may say. Only `production` turns the production checks on; the others are names people use for
#: a machine where they are off on purpose. Anything else may be `production` misspelt.
PROFILES = ("production", "staging", "development", "dev", "test", "testing", "ci", "local")


def check_profile() -> None:
    """Raise RuntimeError when FORTRESS_ENV is set to a name not in PROFILES. Unset or empty is not production."""
    profile = os.environ.get("FORTRESS_ENV")
    if profile and profile not in PROFILES:
        raise RuntimeError(f"Security Exception: FORTRESS_ENV is {profile!r}, which is none of {', '.join(PROFILES)}. "
                           f"Only exactly 'production' turns the production checks on. Refusing to start.")


def check_settings() -> None:
    """check_profile, and in production a strictness setting that means nothing is refused too. Elsewhere
    dit_gate.current_mode still reads it as `record` and logs a warning."""
    from epistemic.dit_gate import _VALID_MODES, MODE_ENV_VAR
    check_profile()
    mode = os.environ.get(MODE_ENV_VAR)
    if os.environ.get("FORTRESS_ENV") == "production" and mode and mode.strip().lower() not in _VALID_MODES:
        raise RuntimeError(f"Security Exception: {MODE_ENV_VAR} is {mode!r}, which is none of "
                           f"{', '.join(_VALID_MODES)}, and would refuse nothing. Refusing to start.")
