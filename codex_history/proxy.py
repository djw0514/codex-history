"""Manage the Windows system proxy preference for independent Codex accounts."""

from .config_edit import option, read_config, set_option

FEATURE = "respect_system_proxy"


def feature_table(enabled):
    return f"[features]\n{FEATURE} = {str(enabled).lower()}\n"


def proxy_enabled(profile):
    """None means absent, which is distinct from an explicit opt-out."""
    return option(read_config(profile)[1], "features", FEATURE, bool)


def set_proxy(profile, enabled=None):
    """Default to repairing missing fields only. Keep an explicit false across restarts."""
    return set_option(profile, "features", FEATURE, True if enabled is None else enabled,
                      backup="proxy", missing_only=enabled is None)


def apply_proxy(profiles, enabled=None):
    changed, errors = 0, []
    for profile in profiles:
        if not profile.managed:
            continue
        try:
            changed += set_proxy(profile, enabled)
        except (OSError, ValueError, RuntimeError) as error:
            reason = str(error) if isinstance(error, ValueError) else "无法读写配置，请检查目录和权限。"
            errors.append(f"{profile.name}　{reason}")
    return changed, errors
