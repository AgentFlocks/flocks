"""Data models for the bundled Flocks Hub."""

from __future__ import annotations

from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


PluginType = Literal["skill", "agent", "tool", "device", "workflow", "webui", "component"]
# Which edition a plugin belongs to: "oss" for the open product's own, or a
# name an extension gives its plugins. What any other name means is the
# extension's business, not the hub's.
PluginEdition = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]

PluginState = Literal[
    "available",
    "installed",
    "partial",
    "updateAvailable",
    "localOnly",
    "broken",
    "incompatible",
]


class HubSource(BaseModel):
    # bundled, github, cloud, or a kind of its own that an extension's
    # provider gives the plugins it delivers (see flocks.hub.providers).
    kind: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")] = "bundled"
    path: Optional[str] = None
    repo: Optional[str] = None
    ref: Optional[str] = None


class HubCompatibility(BaseModel):
    flocks: Optional[str] = None
    os: list[str] = Field(default_factory=list)


class HubDependencies(BaseModel):
    skills: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    python: list[str] = Field(default_factory=list)
    external: list[str] = Field(default_factory=list)


class HubPermissions(BaseModel):
    tools: list[str] = Field(default_factory=list)
    network: bool = False
    shell: bool = False
    filesystem: str = "none"


class HubRisk(BaseModel):
    level: Literal["low", "medium", "high"] = "low"
    reasons: list[str] = Field(default_factory=list)


class HubComponentRef(BaseModel):
    type: PluginType
    id: str
    optional: bool = False
    adoptExisting: bool = False


class HubGuidedInstall(BaseModel):
    """Install through a Rex conversation instead of copying files.

    ``kind`` names a flow the WebUI knows (``rea``: the REA plugin). The Hub
    starts that conversation, and the catalog reports the entry's state from
    the product's own readiness check rather than from copied files.
    """

    kind: str
    title: str = ""


class HubPluginManifest(BaseModel):
    model_config = ConfigDict(extra="allow")

    schemaVersion: str
    id: str
    type: PluginType
    name: str
    nameCn: Optional[str] = None
    description: str = ""
    version: str = "0.0.0"
    author: Optional[str] = None
    license: Optional[str] = None
    homepage: Optional[str] = None
    category: str = "default"
    tags: list[str] = Field(default_factory=list)
    useCases: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    trust: Literal["official", "verified", "community", "experimental", "deprecated"] = "community"
    edition: PluginEdition = "oss"
    source: HubSource = Field(default_factory=HubSource)
    compatibility: HubCompatibility = Field(default_factory=HubCompatibility)
    dependencies: HubDependencies = Field(default_factory=HubDependencies)
    permissions: HubPermissions = Field(default_factory=HubPermissions)
    risk: HubRisk = Field(default_factory=HubRisk)
    entrypoints: list[str] = Field(default_factory=list)
    components: list[HubComponentRef] = Field(default_factory=list)
    checksums: dict[str, str] = Field(default_factory=dict)
    guidedInstall: Optional[HubGuidedInstall] = None


class HubIndexEntry(BaseModel):
    id: str
    type: PluginType
    name: str
    nameCn: Optional[str] = None
    description: str = ""
    descriptionCn: Optional[str] = None
    version: str = "0.0.0"
    category: str = "default"
    tags: list[str] = Field(default_factory=list)
    useCases: list[str] = Field(default_factory=list)
    trust: str = "community"
    riskLevel: str = "low"
    edition: PluginEdition = "oss"
    manifestPath: str
    guidedInstall: Optional[HubGuidedInstall] = None


class HubIndex(BaseModel):
    schemaVersion: str
    generatedAt: Optional[str] = None
    source: HubSource = Field(default_factory=HubSource)
    plugins: list[HubIndexEntry] = Field(default_factory=list)


class InstalledPluginRecord(BaseModel):
    id: str
    type: PluginType
    version: str = "0.0.0"
    source: str = ""
    installedBy: Optional[str] = None
    installedAt: int
    enabled: bool = True
    scope: Literal["global", "project"] = "global"
    checksum: Optional[str] = None
    installPath: Optional[str] = None
    # WebUI packages: the release's payload hashes at install, which tell pages
    # admins added from shipped ones on the next update. Never used to waive backup.
    fileHashes: Optional[dict[str, str]] = None
    backupPath: Optional[str] = None


HubInstallProgressStatus = Literal["pending", "installing", "installed", "skipped", "failed", "completed"]


class HubInstallProgressItem(BaseModel):
    type: PluginType
    id: str
    name: Optional[str] = None
    nameCn: Optional[str] = None
    optional: bool = False
    status: HubInstallProgressStatus = "pending"
    message: Optional[str] = None


class HubInstallProgressEvent(BaseModel):
    event: Literal["start", "item", "complete", "error"]
    id: str
    type: PluginType
    name: str
    nameCn: Optional[str] = None
    total: int = 0
    item: Optional[HubInstallProgressItem] = None
    items: list[HubInstallProgressItem] = Field(default_factory=list)
    record: Optional[InstalledPluginRecord] = None
    message: Optional[str] = None


class HubCatalogEntry(BaseModel):
    id: str
    type: PluginType
    name: str
    nameCn: Optional[str] = None
    description: str = ""
    descriptionCn: Optional[str] = None
    version: str = "0.0.0"
    #: The manifest's author; a colleague's own plugin names its owner. Matched by ``q``.
    author: Optional[str] = None
    category: str = "default"
    tags: list[str] = Field(default_factory=list)
    useCases: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    trust: str = "community"
    riskLevel: str = "low"
    edition: PluginEdition = "oss"
    state: PluginState = "available"
    installedVersion: Optional[str] = None
    source: str = "bundled"
    manifestPath: str
    installPath: Optional[str] = None
    native: bool = False
    brokenReason: Optional[str] = None
    guidedInstall: Optional[HubGuidedInstall] = None
    #: What the signed-in user may do with it, when plugin rules are on
    #: (flocks.plugin_access.hub_catalog); None otherwise.
    access: Optional[dict[str, Any]] = None


class HubTaxonomy(BaseModel):
    schemaVersion: str
    categories: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    tagLabels: dict[str, dict[str, str]] = Field(default_factory=dict)
    useCases: list[str] = Field(default_factory=list)
    useCaseLabels: dict[str, dict[str, str]] = Field(default_factory=dict)
    domains: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    trustLevels: list[str] = Field(default_factory=list)
    riskLevels: list[str] = Field(default_factory=list)


class HubFileNode(BaseModel):
    name: str
    path: str
    type: Literal["file", "directory"]
    size: int = 0
    checksum: Optional[str] = None
    previewable: bool = False
    children: list["HubFileNode"] = Field(default_factory=list)


class HubFileContent(BaseModel):
    path: str
    content: str
    size: int
    checksum: Optional[str] = None
    language: Optional[str] = None
