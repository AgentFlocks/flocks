"""
Skill and Command management routes

Provides API endpoints for skills and commands discovery and management.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import List, Literal, Optional, Set
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator, ConfigDict

from flocks.skill.skill import Skill, SkillInfo, normalize_skill_group
from flocks.skill.installer import SkillInstaller, SkillInstallResult, DepInstallResult
from flocks.command.command import API_SURFACES, Command, CommandInfo
from flocks.server.auth import require_admin, require_user
from flocks.storage.storage import Storage
from flocks.utils.log import Log
from flocks.config.config import get_user_plugins_root
from flocks.plugin_access import guards as plugin_access_guards


def _user_skills_root() -> Path:
    """Return the canonical user-level skills directory (<flocks root>/plugins/skills/)."""
    return get_user_plugins_root() / "skills"


def _is_user_managed_skill(skill: SkillInfo) -> bool:
    """Return True if this skill lives under the user-managed skills root.

    Only user-managed skills (created via POST /api/skills) can be renamed or
    deleted through the API.  Skills discovered from project .flocks/ directories
    or other system locations are read-only from the API's perspective.
    """
    if Skill.is_managed(skill):
        # Served by the deployment's content source, never a user's file.
        return False
    try:
        return Path(skill.location).resolve().is_relative_to(_user_skills_root().resolve())
    except (ValueError, OSError):
        return False


def _validate_skill_name(name: str) -> str:
    """Validate a skill name used as a directory under the skills root.

    The name becomes a filesystem path component, so anything that is not a
    plain lowercase slug (``[a-z0-9]+(-[a-z0-9]+)*``) is rejected with 400.
    This blocks path traversal (``../``), absolute paths and names the skill
    discovery would never list anyway (``Skill._is_valid_name``).
    """
    candidate = (name or "").strip()
    if not candidate:
        raise HTTPException(status_code=422, detail="Skill name must not be empty")
    if not Skill._is_valid_name(candidate):
        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid skill name: use lowercase letters, digits and single hyphens "
                "(e.g. 'my-skill'); path separators and '..' are not allowed"
            ),
        )
    return candidate


def _user_skill_dir(name: str) -> Path:
    """Resolve ``<skills root>/<name>`` and assert it stays inside the root."""
    root = _user_skills_root()
    target = (root / name)
    try:
        if not target.resolve().is_relative_to(root.resolve()):
            raise ValueError("outside root")
    except (ValueError, OSError):
        raise HTTPException(status_code=400, detail="Invalid skill name: path escapes skills directory")
    return target


def _validate_skill_description(description: str) -> str:
    """Descriptions are written into YAML frontmatter; keep them single-line."""
    if "\n" in description or "\r" in description:
        raise HTTPException(status_code=400, detail="Skill description must be a single line")
    return description


router = APIRouter()
log = Log.create(service="skill-routes")


async def _refresh_agents_for_skill_change() -> None:
    """Invalidate agent cache so the next agent load sees latest skills."""
    try:
        from flocks.agent.registry import Agent

        Agent.invalidate_cache()
        log.info("skills.agents_cache_invalidated")
    except Exception as e:
        log.warning("skills.agents_refresh_failed", {"error": str(e)})


# =============================================================================
# Request/Response Models
# =============================================================================

class SkillRequiresResponse(BaseModel):
    bins: Optional[List[str]] = None
    any_bins: Optional[List[str]] = None
    env: Optional[List[str]] = None


class SkillInstallSpecResponse(BaseModel):
    id: Optional[str] = None
    kind: str
    label: Optional[str] = None
    bins: Optional[List[str]] = None
    formula: Optional[str] = None
    package: Optional[str] = None
    url: Optional[str] = None


class SkillResponse(BaseModel):
    """Skill response"""
    name: str = Field(..., description="Skill name")
    group: Optional[str] = None
    group_readonly: bool = False
    description: str = Field(..., description="Skill description")
    location: str = Field(..., description="Path to SKILL.md")
    source: Optional[str] = Field(None, description="Discovery source")
    content: Optional[str] = Field(None, description="Full SKILL.md content")
    category: Optional[str] = Field(None, description="Skill category (e.g. 'system')")
    ui_hidden: bool = Field(False, description="Whether the skill is omitted from user-facing skill UI")
    # Extended fields
    eligible: Optional[bool] = Field(None, description="Whether all requirements are met")
    missing: Optional[List[str]] = Field(None, description="Missing bins/env vars")
    requires: Optional[SkillRequiresResponse] = Field(None, description="Runtime requirements")
    install_specs: Optional[List[SkillInstallSpecResponse]] = Field(
        None, description="Dependency install specs"
    )
    disabled: bool = Field(False, description="Whether the skill is hidden from agent system prompt")


class SkillCreateRequest(BaseModel):
    """Request to create a new skill"""
    name: str = Field(..., description="Skill name")
    group: Optional[str] = None
    description: str = Field(..., description="Skill description")
    content: str = Field(..., description="Skill content (markdown)")
    _validate_group = field_validator("group", mode="before")(normalize_skill_group)
    # The name is checked by _validate_skill_name() in the handlers (400 for an
    # unsafe name, 422 for an empty one), before anything touches the disk.


class SkillMetadataUpdateRequest(BaseModel):
    """Partial native metadata edit; ordinary PUT still requires its full body."""
    model_config = ConfigDict(extra="forbid")
    group: Optional[str] = None
    _validate_group = field_validator("group", mode="before")(normalize_skill_group)


class SkillInstallRequest(BaseModel):
    """Request to install a skill from an external source"""
    source: str = Field(
        ...,
        description=(
            "Install source. Supported formats:\n"
            "  clawhub:<name>         – clawhub.com registry\n"
            "  github:<owner>/<repo>  – GitHub repo\n"
            "  safeskill://...        – SafeSkill package URI\n"
            "  safeskill:<source>     – SafeSkill source alias\n"
            "  https://...            – direct URL to SKILL.md\n"
            "  /local/path            – local file or directory\n"
            "  <owner>/<repo>         – shorthand for GitHub"
        ),
    )
    scope: Literal["global", "project"] = Field(
        default="global",
        description="'global' (default, ~/.flocks/plugins/skills/) or 'project' (.flocks/plugins/skills/)",
    )
    overwrite: bool = Field(
        default=False,
        description="Replace an existing skill with the same name (otherwise 409)",
    )


class SkillInstallResponse(BaseModel):
    success: bool
    skill_name: Optional[str] = None
    location: Optional[str] = None
    message: str = ""
    error: Optional[str] = None


class DepInstallSpecResult(BaseModel):
    success: bool
    spec_id: Optional[str] = None
    command: List[str] = []
    stdout: str = ""
    stderr: str = ""
    returncode: int = 0
    error: Optional[str] = None
    message: Optional[str] = None


class DepInstallResponse(BaseModel):
    results: List[DepInstallSpecResult]


class DepInstallRequest(BaseModel):
    install_id: Optional[str] = Field(
        default=None,
        description="If set, only install the spec with this id",
    )
    timeout_ms: int = Field(default=300_000, gt=0, description="Timeout in milliseconds (default 5 min)")


class SkillToggleResponse(BaseModel):
    """Response from PATCH /api/skills/{name}/toggle."""
    name: str = Field(..., description="Skill name")
    disabled: bool = Field(..., description="New disabled state after toggling")


class CommandResponse(BaseModel):
    """Command response"""
    name: str = Field(..., description="Command name")
    canonical_name: str = Field(..., description="Canonical command name")
    description: str = Field(..., description="Command description")
    template: str = Field(..., description="Command template")
    agent: Optional[str] = Field(None, description="Preferred agent")
    model: Optional[str] = Field(None, description="Preferred model")
    hidden: bool = Field(False, description="Hidden from UI")
    aliases: List[str] = Field(default_factory=list, description="Alternate slash aliases")
    visible_surfaces: List[str] = Field(default_factory=list, description="Surfaces where the command is visible")
    execution_kind: str = Field(..., description="Execution mode: direct, llm, or session_control")
    allow_attachments: bool = Field(False, description="Whether command accepts attachments")
    requires_existing_session: bool = Field(True, description="Whether command requires an existing session")
    channel_safe: bool = Field(False, description="Whether the command is safe to expose on channel surfaces")


def _command_to_response(cmd: CommandInfo) -> CommandResponse:
    return CommandResponse(
        name=cmd.name,
        canonical_name=cmd.canonical_name,
        description=cmd.description,
        template=cmd.template,
        agent=cmd.agent,
        model=cmd.model,
        hidden=cmd.hidden,
        aliases=list(cmd.aliases),
        visible_surfaces=list(cmd.visible_surfaces),
        execution_kind=cmd.execution_kind,
        allow_attachments=cmd.allow_attachments,
        requires_existing_session=cmd.requires_existing_session,
        channel_safe=cmd.channel_safe,
    )


# =============================================================================
# Helpers
# =============================================================================

def _skill_to_response(
    skill: SkillInfo,
    include_content: bool = False,
    disabled_set: Optional[Set[str]] = None,
    content: Optional[str] = None,
) -> SkillResponse:
    if include_content and content is None and not Skill.is_managed(skill):
        try:
            content = Path(skill.location).read_bytes().decode("utf-8")
        except Exception:
            pass

    requires_resp = None
    if skill.requires:
        requires_resp = SkillRequiresResponse(
            bins=skill.requires.bins,
            any_bins=skill.requires.any_bins,
            env=skill.requires.env,
        )

    install_specs_resp = None
    if skill.install_specs:
        install_specs_resp = [
            SkillInstallSpecResponse(
                id=s.id,
                kind=s.kind,
                label=s.label,
                bins=s.bins,
                formula=s.formula,
                package=s.package,
                url=s.url,
            )
            for s in skill.install_specs
        ]

    # When the caller knows the full disabled set (e.g. list endpoints
    # iterating many skills) it passes ``disabled_set`` to avoid one JSON
    # read per skill.  For single-skill responses we fall back to a direct
    # ``Skill.is_disabled`` query so callers can't forget the flag.
    if disabled_set is not None:
        is_disabled = skill.name in disabled_set
    else:
        is_disabled = Skill.is_disabled(skill.name)

    return SkillResponse(
        name=skill.name,
        group=skill.group,
        # PATCH writes only where PUT/DELETE may, so other locations show as read-only.
        group_readonly=skill.group_readonly or not _is_user_managed_skill(skill),
        description=skill.description,
        location=skill.location,
        source=skill.source,
        content=content,
        category=skill.category,
        ui_hidden=skill.ui_hidden,
        eligible=skill.eligible,
        missing=skill.missing,
        requires=requires_resp,
        install_specs=install_specs_resp,
        disabled=is_disabled,
    )


# =============================================================================
# Skill API Endpoints
# =============================================================================

@router.get("/skills", response_model=List[SkillResponse])
async def list_skills():
    """
    Get skill list

    Returns list of all discovered skills from SKILL.md files.
    """
    try:
        skills = await plugin_access_guards.visible_only("skill", await Skill.all(), lambda s: s.name)
        disabled_set = Skill.load_disabled()
        result = [_skill_to_response(skill, disabled_set=disabled_set) for skill in skills]
        log.info("skills.list", {"count": len(result)})
        return result
    except Exception as e:
        log.error("skills.list.error", {"error": str(e)})
        raise HTTPException(status_code=500, detail=f"Failed to list skills: {str(e)}")


@router.get("/skills/status", response_model=List[SkillResponse])
async def skill_status():
    """
    Get skill status with eligibility information

    Returns all skills enriched with `eligible` and `missing` fields based
    on runtime dependency checks (bins in PATH, env vars set).
    """
    try:
        skills = await plugin_access_guards.visible_only("skill", await Skill.all(), lambda s: s.name)
        disabled_set = Skill.load_disabled()
        result = []
        for skill in skills:
            checked = Skill.check_eligibility(skill)
            result.append(_skill_to_response(checked, disabled_set=disabled_set))
        log.info("skills.status", {"count": len(result)})
        return result
    except Exception as e:
        log.error("skills.status.error", {"error": str(e)})
        raise HTTPException(status_code=500, detail=f"Failed to get skill status: {str(e)}")


@router.post("/skills/refresh")
async def refresh_skills(_user=Depends(require_user)):
    """
    Refresh skill list

    Forces re-scanning of skill directories and updates cache.
    """
    try:
        skills = await Skill.refresh()
        await _refresh_agents_for_skill_change()
        log.info("skills.refreshed", {"count": len(skills)})
        return {
            "status": "success",
            "message": f"Refreshed {len(skills)} skills",
            "count": len(skills),
        }
    except Exception as e:
        log.error("skills.refresh.error", {"error": str(e)})
        raise HTTPException(status_code=500, detail=f"Failed to refresh skills: {str(e)}")


@router.post("/skills/install", response_model=SkillInstallResponse, status_code=status.HTTP_200_OK)
async def install_skill(req: SkillInstallRequest, _admin=Depends(require_admin)):
    """
    Install a skill from an external source

    Supported sources:
    - `clawhub:<name>` — clawhub.com registry (OpenClaw ecosystem)
    - `github:<owner>/<repo>` or `<owner>/<repo>` — GitHub repository
    - `safeskill://...` or `safeskill:<source>` — SafeSkill package URI/source
    - `https://...` — direct URL to a SKILL.md file
    - `/local/path` — local filesystem path
    """
    try:
        result = await SkillInstaller.install_from_source(req.source, scope=req.scope, overwrite=req.overwrite)
        if not result.success:
            raise HTTPException(
                status_code=409 if (result.error or "").startswith("Skill already exists") else 422,
                detail=result.error or "Install failed",
            )
        if result.skill_name:
            # A previously deleted skill of the same name must not inherit its
            # stale disabled flag.
            Skill.forget_disabled(result.skill_name)
            Skill.clear_cache()
            await plugin_access_guards.installed("skill", result.skill_name, install_path=result.location)
        await _refresh_agents_for_skill_change()
        log.info("skill.install.api.ok", {"source": req.source, "name": result.skill_name})
        return SkillInstallResponse(
            success=result.success,
            skill_name=result.skill_name,
            location=result.location,
            message=result.message,
        )
    except HTTPException:
        raise
    except Exception as e:
        log.error("skill.install.api.error", {"source": req.source, "error": str(e)})
        raise HTTPException(status_code=500, detail=f"Install failed: {str(e)}")


@router.get("/skills/{name}", response_model=SkillResponse)
async def get_skill(name: str):
    """
    Get skill details

    Returns skill information including full SKILL.md content.
    """
    try:
        skill = await Skill.get(name)
        if not skill:
            raise HTTPException(status_code=404, detail=f"Skill not found: {name}")
        await plugin_access_guards.require("skill", name, "view")

        checked = Skill.check_eligibility(skill)
        disabled_set = Skill.load_disabled()
        content = None
        if Skill.is_managed(checked):
            try:
                content = await Skill.read_body(checked)
            except Exception as exc:
                log.warn("skill.managed.view_failed", {"name": name, "error": str(exc)})
        return _skill_to_response(checked, include_content=True, disabled_set=disabled_set, content=content)
    except HTTPException:
        raise
    except Exception as e:
        log.error("skill.get.error", {"name": name, "error": str(e)})
        raise HTTPException(status_code=500, detail=f"Failed to get skill: {str(e)}")


@router.post("/skills/{name}/install-deps", response_model=DepInstallResponse)
async def install_skill_deps(name: str, req: DepInstallRequest, _admin=Depends(require_admin)):
    """
    Install a skill's tool dependencies

    Executes the install specs declared in the skill's SKILL.md metadata
    (brew, npm, uv, pip, go).  Returns per-spec results.
    """
    # Running what a skill declares is its manager's call (asked before the try: a refusal is no 500).
    await plugin_access_guards.require("skill", name, "manage")
    try:
        results = await SkillInstaller.install_deps(
            name,
            install_id=req.install_id,
            timeout_ms=req.timeout_ms,
        )
        dep_results = [
            DepInstallSpecResult(
                success=r.success,
                spec_id=r.spec_id,
                command=r.command,
                stdout=r.stdout,
                stderr=r.stderr,
                returncode=r.returncode,
                error=r.error,
                message=getattr(r, "message", None) or None,
            )
            for r in results
        ]
        log.info("skill.install_deps.api.ok", {"name": name, "count": len(dep_results)})
        return DepInstallResponse(results=dep_results)
    except Exception as e:
        log.error("skill.install_deps.api.error", {"name": name, "error": str(e)})
        raise HTTPException(status_code=500, detail=f"Failed to install deps: {str(e)}")


@router.post("/skills", response_model=SkillResponse, status_code=status.HTTP_201_CREATED)
async def create_skill(req: SkillCreateRequest, _user=Depends(require_user)):
    """
    Create a new skill

    Creates a new SKILL.md file in the user's skill directory
    (~/.flocks/plugins/skills/<name>/SKILL.md).
    """
    name = _validate_skill_name(req.name)
    _validate_skill_description(req.description)
    try:
        skill_dir = _user_skill_dir(name)
        await _require_new_skill_name(name)
        skill_dir.mkdir(parents=True, exist_ok=False)

        skill_path = skill_dir / "SKILL.md"

        metadata = {"name": req.name, "description": req.description}
        if "group" in req.model_fields_set:
            metadata["group"] = req.group
        full_content = Skill.render_frontmatter("", metadata, body=req.content)

        skill_path.write_bytes(full_content.encode("utf-8"))

        # Defensive cleanup: if a previous skill with this name was disabled
        # and the JSON record was not purged (e.g. manual edit, partial
        # delete), drop the stale flag so the freshly-created skill starts
        # in the enabled state — that is what users expect.
        Skill.forget_disabled(req.name)
        Skill.clear_cache()
        await plugin_access_guards.claim("skill", req.name, new=True)
        await _refresh_agents_for_skill_change()

        log.info("skill.created", {"name": req.name, "path": str(skill_path)})

        return SkillResponse(
            name=req.name,
            group=req.group,
            description=req.description,
            location=str(skill_path),
            source="user",
            content=full_content,
            ui_hidden=False,
            disabled=False,
        )
    except HTTPException:
        raise
    except Exception as e:
        log.error("skill.create.error", {"name": req.name, "error": str(e)})
        raise HTTPException(status_code=500, detail=f"Failed to create skill: {str(e)}")


def _require_writable_skill(skill: SkillInfo) -> None:
    if Skill.is_readonly(skill):
        raise HTTPException(
            status_code=403,
            detail="Built-in skills are read-only; their definitions and group cannot be changed",
        )


async def _require_new_skill_name(name: str) -> Path:
    """Reject create/rename collisions, including user shadows of built-ins."""
    existing = await Skill.get(name)
    if existing is not None:
        _require_writable_skill(existing)
        raise HTTPException(status_code=409, detail=f"Skill already exists: {name}")
    target = _user_skills_root() / name
    # Also protect undiscoverable definitions and existing resource directories.
    if target.exists() or target.is_symlink():
        raise HTTPException(status_code=409, detail=f"Skill directory already exists: {name}")
    return target


@router.patch("/skills/{name}", response_model=SkillResponse)
async def update_skill_metadata(
    name: str, req: SkillMetadataUpdateRequest, _user=Depends(require_user)
):
    """Patch the skill's own frontmatter without editing its Markdown body."""
    try:
        skill = await Skill.get(name)
        if not skill:
            raise HTTPException(status_code=404, detail=f"Skill not found: {name}")
        await plugin_access_guards.require("skill", name, "edit")
        _require_writable_skill(skill)
        if not _is_user_managed_skill(skill):
            raise HTTPException(
                status_code=403,
                detail="Built-in skills are read-only; only user skills (~/.flocks/plugins/skills/) can change group",
            )
        if "group" in req.model_fields_set:
            Skill.update_frontmatter(Path(skill.location), {"group": req.group})
            Skill.clear_cache()
            skill = skill.model_copy(update={"group": req.group})
        # Group metadata does not affect prompts or enable/disable preferences.
        return _skill_to_response(Skill.check_eligibility(skill), include_content=True)
    except HTTPException:
        raise
    except Exception as exc:
        log.error("skill.metadata.update.error", {"name": name, "error": str(exc)})
        raise HTTPException(status_code=500, detail=f"Failed to update skill metadata: {exc}")


@router.put("/skills/{name}", response_model=SkillResponse)
async def update_skill(name: str, req: SkillCreateRequest, _user=Depends(require_user)):
    """
    Update a skill.

    If req.name differs from name (rename), only user-managed skills
    (~/.flocks/plugins/skills/) can be renamed; creates new directory,
    writes file, removes old directory.
    """
    try:
        skill = await Skill.get(name)
        if not skill:
            raise HTTPException(status_code=404, detail=f"Skill not found: {name}")

        target_name = _validate_skill_name(req.name)
        _validate_skill_description(req.description)
        await plugin_access_guards.require("skill", name, "manage" if target_name != name else "edit")
        _require_writable_skill(skill)
        metadata = {"name": req.name, "description": req.description}
        if "group" in req.model_fields_set:
            metadata["group"] = req.group
        existing_content = Path(skill.location).read_bytes().decode("utf-8")
        full_content = Skill.render_frontmatter(existing_content, metadata, body=req.content)
        is_rename = target_name != name

        if is_rename:
            if skill.source == 'project':
                raise HTTPException(
                    status_code=400,
                    detail="Built-in project skills (.flocks/plugins/skills/) cannot be renamed",
                )
            if not _is_user_managed_skill(skill):
                raise HTTPException(
                    status_code=403,
                    detail="Built-in skills are read-only; only user skills (~/.flocks/plugins/skills/) can be renamed",
                )
            new_dir = _user_skill_dir(target_name)
            await _require_new_skill_name(target_name)
            new_path = new_dir / "SKILL.md"
            new_dir.mkdir(parents=True, exist_ok=False)
            new_path.write_bytes(full_content.encode("utf-8"))

            old_dir = Path(skill.location).parent
            if old_dir.exists() and old_dir != new_dir:
                remaining = [f for f in old_dir.iterdir() if f.name != "SKILL.md"]
                if not remaining:
                    shutil.rmtree(old_dir)
                else:
                    old_file = old_dir / "SKILL.md"
                    if old_file.exists():
                        old_file.unlink()
                    log.warning("skill.rename.kept_old_dir", {
                        "old_dir": str(old_dir),
                        "remaining_files": [f.name for f in remaining],
                    })
            location = str(new_path)
            # Carry the disabled flag (if any) across to the new name so the
            # user's preference survives renames.
            Skill.rename_disabled(name, req.name)
            await plugin_access_guards.rename("skill", name, req.name)
            log.info("skill.renamed", {"old": name, "new": req.name, "path": location})
        else:
            if not _is_user_managed_skill(skill):
                raise HTTPException(
                    status_code=403,
                    detail="Built-in skills are read-only; only user skills (~/.flocks/plugins/skills/) can be updated",
                )
            Path(skill.location).write_bytes(full_content.encode("utf-8"))
            location = skill.location
            log.info("skill.updated", {"name": name, "path": location})

        Skill.clear_cache()
        await _refresh_agents_for_skill_change()
        return SkillResponse(
            name=req.name,
            group=Skill._parse_frontmatter(full_content).get("group"),
            description=req.description,
            location=location,
            source=skill.source,
            content=full_content,
            ui_hidden=skill.ui_hidden,
            # Reflect the post-update disabled state so the UI doesn't
            # report ``disabled=False`` when the user actually renamed a
            # disabled skill (Skill.rename_disabled migrates the flag).
            disabled=Skill.is_disabled(req.name),
        )
    except HTTPException:
        raise
    except Exception as e:
        log.error("skill.update.error", {"name": name, "error": str(e)})
        raise HTTPException(status_code=500, detail=f"Failed to update skill: {str(e)}")


@router.delete("/skills/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_skill(name: str, _user=Depends(require_user)):
    """
    Delete a skill

    Removes the skill directory.  Only user-managed skills
    (~/.flocks/plugins/skills/) can be deleted via the API.
    """
    try:
        skill = await Skill.get(name)
        if not skill:
            raise HTTPException(status_code=404, detail=f"Skill not found: {name}")
        await plugin_access_guards.require("skill", name, "manage")

        _require_writable_skill(skill)
        if not _is_user_managed_skill(skill):
            raise HTTPException(
                status_code=403,
                detail="Built-in skills are read-only; only user skills (~/.flocks/plugins/skills/) can be deleted",
            )

        skill_dir = Path(skill.location).parent
        if skill_dir.exists():
            shutil.rmtree(skill_dir)

        from flocks.hub import local as hub_local

        hub_local.remove_installed_record("skill", name)
        # Drop any lingering disabled-flag for this skill so the JSON file
        # does not accumulate ghost entries.
        Skill.forget_disabled(name)
        Skill.clear_cache()
        await plugin_access_guards.forget("skill", name)
        await _refresh_agents_for_skill_change()

        log.info("skill.deleted", {"name": name})
        return None
    except HTTPException:
        raise
    except Exception as e:
        log.error("skill.delete.error", {"name": name, "error": str(e)})
        raise HTTPException(status_code=500, detail=f"Failed to delete skill: {str(e)}")


@router.patch("/skills/{name}/toggle", response_model=SkillToggleResponse)
async def toggle_skill_visibility(name: str, _user=Depends(require_user)):
    """
    Toggle skill visibility in agent system prompt.

    Flips the ``disabled`` flag for the given skill.  When disabled, the skill
    is excluded from the agent system prompt (via :meth:`Skill.list_enabled`)
    and the ``skill`` tool will refuse to load it.  The state is persisted in
    ``~/.flocks/config/skill_settings.json``.
    """
    try:
        skill = await Skill.get(name)
        if not skill:
            raise HTTPException(status_code=404, detail=f"Skill not found: {name}")
        await plugin_access_guards.require("skill", name, "manage")

        now_disabled = Skill.toggle_disabled(name)
        await _refresh_agents_for_skill_change()
        log.info("skill.toggled", {"name": name, "disabled": now_disabled})
        return SkillToggleResponse(name=name, disabled=now_disabled)
    except HTTPException:
        raise
    except Exception as e:
        log.error("skill.toggle.error", {"name": name, "error": str(e)})
        raise HTTPException(status_code=500, detail=f"Failed to toggle skill: {str(e)}")


# =============================================================================
# Command API Endpoints
# =============================================================================

@router.get("/commands", response_model=List[CommandResponse])
async def list_commands():
    """
    Get command list

    Returns list of all registered slash commands.
    """
    try:
        commands = Command.list_for_surfaces(API_SURFACES)

        result = []
        for cmd in commands:
            result.append(_command_to_response(cmd))

        log.info("commands.list", {"count": len(result)})
        return result
    except Exception as e:
        log.error("commands.list.error", {"error": str(e)})
        raise HTTPException(status_code=500, detail=f"Failed to list commands: {str(e)}")


@router.get("/commands/{name}", response_model=CommandResponse)
async def get_command(name: str):
    """
    Get command details

    Returns detailed information about a specific command.
    """
    try:
        cmd = Command.get(name)
        if not cmd:
            raise HTTPException(status_code=404, detail=f"Command not found: {name}")

        return _command_to_response(cmd)
    except HTTPException:
        raise
    except Exception as e:
        log.error("command.get.error", {"name": name, "error": str(e)})
        raise HTTPException(status_code=500, detail=f"Failed to get command: {str(e)}")
