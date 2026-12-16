"""Records of who may see, use and edit which plugin.

One rule per plugin keeps the plugin's grants and, for a personal plugin,
its owner.  A grant names a subject (everyone, a system role -- the admins or
the members --, a user group or one user) and a level:

* ``deny``  -- hidden and not callable, over every positive grant (admins and
  the owner are never denied);
* ``view``  -- listed, its details readable, not callable (may ask to use it);
* ``use``   -- callable in conversations, workflows and pages;
* ``edit``  -- its content may be changed (never for official plugins; for
  others than the owner and admins only skills and agents without code:
  workflows, tools and the like run on the server).

A plugin without a rule keeps what every plugin had before rules existed:
everyone may use it (a personal plugin always has a rule, created with it).
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


Level = Literal["none", "view", "use", "edit"]
GrantLevel = Literal["deny", "view", "use", "edit"]
SubjectKind = Literal["all", "role", "group", "user"]
Ownership = Literal["official", "personal"]

LEVEL_RANK: dict[str, int] = {"none": 0, "view": 1, "use": 2, "edit": 3}

#: The system roles a grant may name (``role:admin``, ``role:member``); everyone is ``all``.
ROLE_IDS: tuple[str, ...] = ("admin", "member")

#: Plugin types the rules apply to (the hub's types).
PLUGIN_TYPES: tuple[str, ...] = ("skill", "agent", "workflow", "tool", "device", "webui", "component")

#: Types whose content others than the owner may be allowed to edit: prompts
#: and settings.  The rest runs on the server (a workflow's python nodes run in
#: its process), so only the owner and admins change it.
EDITABLE_BY_OTHERS: frozenset[str] = frozenset({"skill", "agent"})


def plugin_key(plugin_type: str, plugin_id: str) -> str:
    return f"{plugin_type}:{plugin_id}"


class GrantSubject(BaseModel):
    kind: SubjectKind
    id: str = ""

    def key(self) -> str:
        return "all" if self.kind == "all" else f"{self.kind}:{self.id}"


class Grant(BaseModel):
    subject: GrantSubject
    level: GrantLevel = "use"


class PluginRule(BaseModel):
    type: str
    id: str
    grants: list[Grant] = Field(default_factory=list)
    #: The user a personal plugin belongs to; None for official plugins.
    owner_id: Optional[str] = None
    #: The hub's id of a plugin installed from the hub, when it differs from its
    #: runtime name (an agent directory named unlike its agent).
    hub_id: Optional[str] = None
    #: The hub suite this part was installed with: its grants follow the suite's
    #: until they are set on their own (flocks.plugin_access.service._follow_suite).
    suite_id: Optional[str] = None
    created_at: int = 0
    updated_at: int = 0
    updated_by: Optional[str] = None


class UserGroup(BaseModel):
    id: str
    name: str
    description: str = ""
    members: list[str] = Field(default_factory=list)
    disabled: bool = False
    created_at: int = 0
    updated_at: int = 0


class AccessSettings(BaseModel):
    #: Who may use a plugin installed from now on, unless the installer picks otherwise.
    #: High-risk plugins start closed whatever this says.
    new_plugin_default: Literal["all", "none"] = "all"
    #: Members see the plugins not open to them (greyed out) and may ask to use them.
    members_can_discover: bool = True


class AccessState(BaseModel):
    """Everything but the requests, kept as one record (one read, one version)."""

    version: int = 0
    settings: AccessSettings = Field(default_factory=AccessSettings)
    groups: dict[str, UserGroup] = Field(default_factory=dict)
    rules: dict[str, PluginRule] = Field(default_factory=dict)


RequestKind = Literal["use", "share", "transfer"]
RequestStatus = Literal["pending", "approved", "rejected", "invalid", "cancelled"]


class AccessRequest(BaseModel):
    """Something waiting for an admin (use, share) or for a colleague (transfer)."""

    id: str
    kind: RequestKind
    type: str
    plugin_id: str
    plugin_name: str = ""
    requester_id: str
    requester_name: str = ""
    #: transfer: who is asked to take the plugin over.
    target_user_id: Optional[str] = None
    target_user_name: Optional[str] = None
    #: share: the grants the owner asked for (replacing the current positive ones).
    proposed_grants: list[Grant] = Field(default_factory=list)
    #: The plugin as it was asked about: owner and grants digest.  A decision on a
    #: request whose plugin moved on since is not applied (the request is invalid).
    snapshot_owner_id: Optional[str] = None
    snapshot_digest: str = ""
    note: str = ""
    status: RequestStatus = "pending"
    created_at: int = 0
    decided_at: Optional[int] = None
    decided_by: Optional[str] = None
    decided_by_name: Optional[str] = None
    decision_note: str = ""
