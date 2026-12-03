"""Pydantic models for WebUI page plugins."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class WebUIPageManifest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(..., description="Stable page identifier")
    title: str = Field(..., description="Navigation label")
    titleEn: Optional[str] = Field(None, description="English navigation label", alias="titleEn")
    route: str = Field(..., description="WebUI route path")
    icon: str = Field("LayoutDashboard", description="Lucide icon name")
    order: int = Field(100, description="Sort order in navigation")
    enabled: bool = Field(True, description="Whether page appears in navigation")
    placement: Literal["home.after"] = Field(
        "home.after",
        description="Where to insert the nav item",
    )
    entry: str = Field("src/index.tsx", description="Source entry relative to page dir")
    updatedAt: int = Field(0, description="Last manifest update timestamp (ms)")


class WebUIWorkspaceManifest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(..., description="Stable workspace identifier")
    version: str = Field("0.0.0", description="Workspace package version")
    title: str = Field(..., description="Navigation label")
    titleEn: Optional[str] = Field(None, description="English navigation label", alias="titleEn")
    icon: str = Field("LayoutDashboard", description="Lucide icon name")
    order: int = Field(100, description="Sort order in navigation")
    enabled: bool = Field(True, description="Whether workspace appears in navigation")
    placement: Literal["sceneWorkspace", "aiWorkbench"] = Field(
        "sceneWorkspace",
        description="Where to insert the nav item",
    )
    defaultPageId: Optional[str] = Field(None, description="Preferred default page id", alias="defaultPageId")
    sections: list["WebUIWorkspaceSectionManifest"] = Field(
        default_factory=list,
        description="Workspace navigation sections",
    )


class WebUIWorkspaceSectionManifest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(..., description="Stable section identifier")
    label: str = Field(..., description="Section label")
    labelEn: Optional[str] = Field(None, description="English section label", alias="labelEn")
    query: dict[str, str] = Field(default_factory=dict, description="Query parameters for this navigation view")
    pageIds: list[str] = Field(
        default_factory=list,
        description="Page ids in this section",
        alias="pageIds",
    )
    defaultPageId: Optional[str] = Field(
        None,
        description="Preferred default page id for this section",
        alias="defaultPageId",
    )
    contentPadding: Literal["comfortable", "none"] = Field(
        "comfortable",
        description="Whether the host should add standard page padding",
        alias="contentPadding",
    )
    themeOverride: Optional[Literal["light", "dark"]] = Field(
        None,
        description="Temporary theme override while viewing pages in this section",
        alias="themeOverride",
    )
    flat: bool = Field(
        False,
        description="Show the section as one navigation item named by its label, without a group header",
    )
    icon: Optional[str] = Field(None, description="Icon of the navigation item of a flat section")


class WebUIPageBuildMeta(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    hash: str = Field("", description="Content hash for cache busting")
    builtAt: int = Field(0, description="Build timestamp (ms)")
    status: Literal["idle", "building", "ready", "failed"] = Field("idle")
    error: Optional[str] = Field(None, description="Last build error message")
    runtime: str = Field("webui_page", description="Builder runtime marker")
    runtimeVersion: int = Field(1, description="Builder runtime version")
    sdkImport: str = Field("@flocks/webui-contract-sdk", description="SDK import marker")


class WebUIPageApiMeta(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    status: Literal["idle", "ready", "failed"] = Field("idle")
    loadedAt: int = Field(0, description="Runtime load timestamp (ms)")
    error: Optional[str] = Field(None, description="Last API runtime error")
    routes: list[dict[str, str]] = Field(default_factory=list, description="Loaded route descriptors")


class WebUIPageListItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True, by_alias=True)

    id: str
    title: str
    titleEn: Optional[str] = Field(None, alias="titleEn")
    route: str
    icon: str
    order: int
    enabled: bool
    placement: str
    buildHash: str = Field("", alias="buildHash")
    buildStatus: str = Field("idle", alias="buildStatus")
    workspaceId: Optional[str] = Field(None, alias="workspaceId")
    workspaceTitle: Optional[str] = Field(None, alias="workspaceTitle")
    workspaceTitleEn: Optional[str] = Field(None, alias="workspaceTitleEn")
    workspaceRoute: Optional[str] = Field(None, alias="workspaceRoute")


class WebUIWorkspaceListItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True, by_alias=True)

    id: str
    version: str = "0.0.0"
    title: str
    titleEn: Optional[str] = Field(None, alias="titleEn")
    route: str
    icon: str
    order: int
    enabled: bool
    placement: str
    defaultPageId: Optional[str] = Field(None, alias="defaultPageId")
    sections: list[WebUIWorkspaceSectionManifest] = Field(default_factory=list)
    pages: list[WebUIPageListItem] = Field(default_factory=list)
    # Scene suite (hub component) that ships this workspace; None for a
    # workspace no suite in the catalog knows about.
    suiteId: Optional[str] = Field(None, alias="suiteId")
    # Checked into the project (<project>/.flocks/plugins/contracts/webui)
    # rather than installed into the user root.
    native: bool = False
    # A hub access policy locked it (flocks.hub.access): the workspace stays
    # installed but must not open; the reason is the policy's own.
    locked: bool = False
    lockReason: Optional[str] = Field(None, alias="lockReason")
    # Where its suite's entry is listed (flocks.hub.scenes): "top" keeps a
    # top-level tab (suites installed before the SOC menu), "soc" lists it in
    # the workbench's SOC menu only; None for a workspace no suite ships.
    navPlacement: Optional[str] = Field(None, alias="navPlacement")


class WebUIPageDetail(BaseModel):
    model_config = ConfigDict(populate_by_name=True, by_alias=True)

    manifest: WebUIPageManifest
    build: WebUIPageBuildMeta
    sourceFiles: list[str] = Field(default_factory=list, alias="sourceFiles")
