"""Who may see, use and edit which plugin (requirement: 插件权限管理与隔离 v0.5).

Rules apply where there are several users (see :func:`users.enabled`).
:func:`register` installs them in the running process: the tool gate hook,
the turn's tool filter and the hub access policy.
"""

from __future__ import annotations


def register() -> None:
    from flocks.plugin_access import hook, hub_policy, runtime

    hook.register()
    runtime.register()
    hub_policy.register()
