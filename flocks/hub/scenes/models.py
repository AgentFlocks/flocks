"""What the scene manager keeps about a scene suite besides its hub files.

A scene suite is a hub ``component``.  Its definition, pages and other parts
are hub plugins; what this package adds is the state of the suite's instance
in this deployment (when it was installed, whether it is switched on, where
its entry lives, whether its configuration passed the check), its
configuration (kept apart from the package, so an update never resets it),
the record of the operations run on it, and each user's own groups.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator


SceneOrigin = Literal["builtin", "custom"]
SceneVisibility = Literal["builtin", "enterprise", "private"]
# Where a scene's business entry is listed: the SOC menu of the workbench
# (every suite installed by this version) or a top-level tab (suites that
# already had one before the SOC menu existed keep it).
NavPlacement = Literal["top", "soc"]
# unconfigured: no configuration saved yet; pending: saved, not yet checked
# (or changed since the last check); validated: the saved configuration passed
# the run check; failed: the last check of the saved configuration failed.
ConfigState = Literal["unconfigured", "pending", "validated", "failed"]
Availability = Literal["available", "comingSoon"]

OperationType = Literal[
    "install",
    "update",
    "uninstall",
    "enable",
    "disable",
    "configure",
    "validate",
    "restoreConfig",
]
OperationStatus = Literal["running", "success", "failed", "cancelled"]


class SceneCheck(BaseModel):
    """One line of a run-condition check."""

    id: str
    label: str
    ok: bool
    detail: Optional[str] = None


class SceneValidationResult(BaseModel):
    ok: bool
    checkedAt: int
    configVersion: int = 0
    packageVersion: Optional[str] = None
    checks: list[SceneCheck] = Field(default_factory=list)
    message: Optional[str] = None


class SceneInstance(BaseModel):
    """The suite's instance in this deployment.

    Absent for a suite installed before the scene manager kept instances:
    such a suite keeps working as it did (its configuration counts as checked
    and its top-level tab stays), see :func:`flocks.hub.scenes.service.instance_view`.
    """

    suiteId: str
    installedAt: Optional[int] = None
    installedVersion: Optional[str] = None
    enabled: bool = True
    navPlacement: NavPlacement = "soc"
    configState: ConfigState = "unconfigured"
    validatedConfigVersion: Optional[int] = None
    validatedPackageVersion: Optional[str] = None
    validation: Optional[SceneValidationResult] = None
    # What the installed version declares about its configuration, kept when
    # it is installed or updated: by then the catalog may offer a newer
    # version whose manifest declares something else.  None: not recorded
    # (an instance of an earlier scene manager); the installed files say.
    installedDeclared: Optional[bool] = None
    installedDeclaration: Optional[dict[str, Any]] = None
    # The first install that wrote this instance before its files moved (its operation id), until
    # it commits: that install's cleanup removes this instance only while it is still its own.
    pendingInstall: Optional[str] = None
    updatedAt: int = 0


class SceneConfigOption(BaseModel):
    value: Any
    label: str
    labelEn: Optional[str] = None


ConfigFieldType = Literal["string", "text", "number", "integer", "boolean", "enum", "multiEnum", "secret", "url"]


class SceneConfigField(BaseModel):
    key: str = Field(..., pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
    label: str
    labelEn: Optional[str] = None
    type: ConfigFieldType = "string"
    required: bool = False
    default: Any = None
    options: list[SceneConfigOption] = Field(default_factory=list)
    description: str = ""
    placeholder: Optional[str] = None
    # A field asked for only once the field it depends on has a value.
    dependsOn: Optional[str] = None
    min: Optional[float] = None
    max: Optional[float] = None
    pattern: Optional[str] = None


class SceneConfigDeclaration(BaseModel):
    """The configuration a scene declares (``config.schema.json`` next to its manifest).

    An empty ``fields`` list is a declaration too: the scene needs nothing
    filled in, and its run conditions are still checked.
    """

    schemaVersion: str = "scene.config.v1"
    fields: list[SceneConfigField] = Field(default_factory=list)


class SceneConfigVersion(BaseModel):
    version: int
    # Secret fields are kept by the secret store; here they read {"$secret": true}.
    values: dict[str, Any] = Field(default_factory=dict)
    savedAt: int
    savedBy: Optional[str] = None
    savedByName: Optional[str] = None
    packageVersion: Optional[str] = None
    # A version saved and later checked keeps the result of that check, so a
    # maintainer can tell which earlier versions passed when restoring one.
    validatedOk: Optional[bool] = None


class PreparedConfig(BaseModel):
    """Values for fields a newer version adds, filled in before updating to it.

    They stay apart from the current configuration until the update to
    ``targetVersion`` succeeds; the current configuration is never touched.
    """

    targetVersion: str
    values: dict[str, Any] = Field(default_factory=dict)
    savedAt: int = 0


class SceneConfigStore(BaseModel):
    suiteId: str
    current: int = 0
    versions: list[SceneConfigVersion] = Field(default_factory=list)
    prepared: Optional[PreparedConfig] = None


class SceneOperationStep(BaseModel):
    id: str
    label: str
    status: Literal["pending", "running", "success", "failed", "skipped"] = "pending"
    detail: Optional[str] = None
    startedAt: Optional[int] = None
    finishedAt: Optional[int] = None


class SceneOperationRecord(BaseModel):
    id: str
    suiteId: str
    type: OperationType
    status: OperationStatus = "running"
    fromVersion: Optional[str] = None
    toVersion: Optional[str] = None
    operatorId: Optional[str] = None
    operatorName: Optional[str] = None
    startedAt: int
    finishedAt: Optional[int] = None
    reason: Optional[str] = None
    configPreserved: Optional[bool] = None
    steps: list[SceneOperationStep] = Field(default_factory=list)


class SceneGroup(BaseModel):
    id: str
    name: str = Field(..., min_length=1, max_length=32)


class SceneGroups(BaseModel):
    """One user's groups: they order and file scenes for that user only."""

    groups: list[SceneGroup] = Field(default_factory=list)
    members: dict[str, str] = Field(default_factory=dict)

    @field_validator("groups")
    @classmethod
    def _each_group_once(cls, groups: list[SceneGroup]) -> list[SceneGroup]:
        # The order route once stored a group named twice in an order as two copies: it reads once.
        once: dict[str, SceneGroup] = {}
        for group in groups:
            once.setdefault(group.id, group)
        return list(once.values())


class ScenePins(BaseModel):
    """The scenes one user pinned to the top navigation, in the order of their tabs."""

    ids: list[str] = Field(default_factory=list)


class SceneCapability(BaseModel):
    """A part of the suite as its package lists it."""

    type: str
    id: str
    name: Optional[str] = None
    optional: bool = False
    # Tool and agent parts are named in the overview; any other type is listed
    # with an unconfirmed kind (the original files stay the reference).
    recognized: bool = False


class SceneMeta(BaseModel):
    """What the suite's own manifest says about it as a scene (its ``scene`` block)."""

    category: Optional[str] = None
    categoryEn: Optional[str] = None
    order: Optional[int] = None
    icon: Optional[str] = None
    availability: Availability = "available"
    composition: list[str] = Field(default_factory=list)
    hasWebui: bool = False
    workspaceId: Optional[str] = None
