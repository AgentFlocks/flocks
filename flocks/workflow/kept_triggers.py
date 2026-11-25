"""The triggers set up on workflows somebody else replaces, kept when they do.

Triggers are part of a workflow's definition (``workflow.json``).  The
definitions in the installation's own tree are not the user's: an update
replaces them, and an upgrade to a managed release runs from that release's own
copies.  What was set up on one -- its webhooks, its schedule, which of them is
on -- went with the old file.

So the triggers of such a workflow are kept in a file of their own with the
installation's data as well, and are part of the definition wherever it is
read, unless the file declares triggers itself.  Those written into the file by
an earlier version, or by hand, are taken into the kept ones at every start and
stop, before anything can replace the file.

A release replaces only the copies nobody has changed: there the triggers are
in the file of their own only.

A workflow installed from the Hub is the user's, with its triggers in its own
file: there an update carries them over (:func:`carry_over`).
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, NamedTuple, Optional

from pydantic import ValidationError

from flocks.config.config import Config
from flocks.utils.log import Log

log = Log.create(service="workflow.kept-triggers")

#: What is set up on an installation, of a trigger its package ships: whether it is on, where it listens or when it
#: runs, who may call it, what it lets through and what it is called.  The rest of it (what it passes to the workflow,
#: how that runs) belongs to the workflow's code and comes with it.
_SET_UP_HERE = ("name", "description", "enabled", "source", "auth", "filter")


class Kept(NamedTuple):
    triggers: List[Dict[str, Any]]
    updated_at: int


def is_release_copy(wf_dir: Path) -> bool:
    """Whether a managed release put the workflow in *wf_dir* there."""
    from flocks.plugin import shipped

    return shipped.is_shipped(wf_dir / "workflow.json")


def is_shipped(wf_dir: Path) -> bool:
    """Whether *wf_dir* is in the installation's own tree, or a managed release's copy of what is."""
    from flocks.workflow.fs_store import is_system_workflow_definition

    return is_system_workflow_definition(wf_dir) or is_release_copy(wf_dir)


def declared(workflow_json: Any) -> Optional[List[Any]]:
    """The triggers a definition declares, as written; None when it declares none."""
    from flocks.workflow.triggers.models import workflow_json_declares_triggers

    if not workflow_json_declares_triggers(workflow_json):
        return None
    return workflow_json["triggers"] if "triggers" in workflow_json else workflow_json["metadata"]["triggers"]


def _path(workflow_id: str) -> str:
    """The file kept for a workflow.  The data directory may be behind a link, what is in it may not."""
    return str(Config.get_data_path().resolve() / "workflow_triggers" / f"{workflow_id}.json")


def _text(path: str) -> Optional[str]:
    from flocks.tool import nofollow

    found = nofollow.read_text(path)
    return None if found is None else found.text


def load(workflow_id: str) -> Optional[Kept]:
    """The kept triggers of a workflow; None when there are none, or they cannot be read."""
    from flocks.workflow.fs_store import is_safe_workflow_id
    from flocks.workflow.triggers.models import normalize_trigger_definitions

    if not is_safe_workflow_id(workflow_id):
        return None
    try:
        text = _text(_path(workflow_id))
        if text is None:
            return None
        kept = json.loads(text)
        normalize_trigger_definitions(kept["triggers"])
        return Kept(list(kept["triggers"]), int(kept.get("updatedAt") or 0))
    except Exception as exc:
        log.error("workflow.kept_triggers.unreadable", {"workflow_id": workflow_id, "error": _reason(exc)})
        return None


def _reason(exc: Exception) -> str:
    """What is wrong, without what was read: a validation error quotes the value, and a trigger holds keys."""
    if isinstance(exc, ValidationError):
        return "; ".join(f"{'.'.join(map(str, error['loc']))}: {error['type']}" for error in exc.errors(include_input=False))
    return str(exc)


def save(workflow_id: str, triggers: Optional[List[Dict[str, Any]]]) -> None:
    """Keep *triggers* for a workflow; None to keep none."""
    kept = None if triggers is None else json.dumps(
        {"workflowId": workflow_id, "triggers": triggers, "updatedAt": int(time.time() * 1000)},
        ensure_ascii=False, indent=2,
    )
    _put(_path(workflow_id), kept)


def _put(path: str, text: Optional[str]) -> None:
    from flocks.tool import nofollow
    from flocks.workflow.definition_io import _atomic_write

    before = nofollow.read_text(path)
    if text is not None:
        _atomic_write(path, text, before=before, newline=None)  # private: a webhook's key is in it
    elif before is not None:
        nofollow.remove(path, expect=before.identity)


def of(wf_dir: Path, workflow_id: str, workflow_json: Dict[str, Any]) -> Optional[Kept]:
    """The kept triggers that belong to the definition *workflow_json*, as *wf_dir* holds it; None when it has its own."""
    if declared(workflow_json) is not None or not is_shipped(wf_dir):
        return None
    return load(workflow_id)


def keep(wf_dir: Path, workflow_id: str, triggers: List[Dict[str, Any]]) -> bool:
    """Save the triggers of a release's copy without touching it.

    False, and nothing saved, when the definition is to be saved with them: any other workflow, and a copy whose file
    has triggers of its own.
    """
    if not is_release_copy(wf_dir) or _declared_in_file(wf_dir) is not None:
        return False
    save(workflow_id, triggers)
    return True


def for_file(wf_dir: Path, workflow_json: Dict[str, Any]) -> Dict[str, Any]:
    """What *wf_dir* is to hold of the definition *workflow_json*: a release's copy, not its triggers."""
    if not is_release_copy(wf_dir):
        return workflow_json
    definition = {key: value for key, value in workflow_json.items() if key != "triggers"}
    metadata = definition.get("metadata")
    if isinstance(metadata, dict) and "triggers" in metadata:
        definition["metadata"] = {key: value for key, value in metadata.items() if key != "triggers"}
    return definition


@contextmanager
def _meanwhile(workflow_id: str, triggers: Optional[List[Any]]) -> Iterator[None]:
    """Keep *triggers* (None: none) for a workflow while the body runs; as they were if it fails."""
    path = _path(workflow_id)
    before = _text(path)
    save(workflow_id, triggers)
    try:
        yield
    except BaseException:
        _put(path, before)
        raise


@contextmanager
def saving(wf_dir: Path, workflow_id: str, workflow_json: Dict[str, Any]) -> Iterator[None]:
    """Keep the triggers of the definition *workflow_json* while the body saves it in *wf_dir*; as they were if it fails.

    One that declares none says nothing about them (an API caller often sends only nodes and edges): those in force
    stay.  An empty list takes them away.
    """
    triggers = declared(workflow_json)
    if triggers is None:
        triggers = _declared_in_file(wf_dir)
    if triggers is None or not is_shipped(wf_dir):
        yield
        return
    with _meanwhile(workflow_id, triggers):
        yield


@contextmanager
def removing(workflow_id: str, wf_dirs: Iterable[Path]) -> Iterator[None]:
    """Keep none for a workflow while the body deletes it from *wf_dirs*; as they were if it fails."""
    if not any(is_shipped(wf_dir) for wf_dir in wf_dirs):
        yield
        return
    with _meanwhile(workflow_id, None):
        yield


def adopt() -> None:
    """Keep the triggers that shipped definitions declare in their own files, before anything replaces those."""
    from flocks.workflow.fs_store import workflow_scan_dirs

    for root, _source in workflow_scan_dirs():
        try:
            entries = sorted(root.iterdir())
        except OSError:
            continue
        for wf_dir in entries:
            try:
                if not is_shipped(wf_dir):
                    continue
                triggers = _declared_in_file(wf_dir)
                if triggers is None:
                    continue
                kept = load(wf_dir.name)
                if kept is None or kept.triggers != triggers:
                    save(wf_dir.name, triggers)
            except Exception as exc:
                log.warning("workflow.kept_triggers.adopt_failed", {"workflow_id": wf_dir.name, "error": _reason(exc)})


def _declared_in_file(wf_dir: Path) -> Optional[List[Any]]:
    from flocks.workflow.definition_io import WorkflowDefinitionError, parse_definition

    definition = wf_dir / "workflow.json"
    try:
        return declared(parse_definition(definition.read_text(encoding="utf-8"), definition.name))
    except (OSError, UnicodeError, WorkflowDefinitionError):
        return None


#: One trigger of each of these types to a workflow (the trigger routes refuse a second).
_ONE_OF_EACH = frozenset({"schedule", "kafka", "syslog"})


def carry_over(installed: Any, incoming: Dict[str, Any]) -> Dict[str, Any]:
    """*incoming*, the definition that replaces *installed*, with the triggers set up on that one.

    A package ships its triggers off, and an update must not turn off what runs.  A trigger both have keeps what is
    set up here (``_SET_UP_HERE``), one added here stays, one only *incoming* has comes with it, unless one of its type
    is here in its place.  *incoming* as it is where the installed triggers are none anybody can use.
    """
    from flocks.workflow.triggers.models import normalize_trigger_definitions

    mine, theirs = ([trigger for trigger in declared(definition) or [] if trigger is not None] for definition in (installed, incoming))
    try:
        normalize_trigger_definitions(mine)
        normalize_trigger_definitions(theirs)
    except ValueError:
        return incoming
    return {**incoming, "triggers": _merged(_in_force(mine), theirs)} if mine else incoming


def _in_force(triggers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Those that run: the last of an id, and of a type there is one of (the runtime takes the last)."""
    running: List[Dict[str, Any]] = []
    for trigger in reversed(triggers):
        if not any(
            trigger.get("id") and other.get("id") == trigger["id"]
            or other["type"] == trigger["type"] and trigger["type"] in _ONE_OF_EACH
            for other in running
        ):
            running.append(trigger)
    return running[::-1]


def _merged(mine: List[Dict[str, Any]], theirs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    types = {trigger["type"] for trigger in mine}
    merged: List[Dict[str, Any]] = []
    for shipped in theirs:
        kept = next((trigger for trigger in mine if shipped.get("id") and trigger.get("id") == shipped["id"]), None)
        if kept is None:
            if shipped["type"] not in types & _ONE_OF_EACH:
                merged.append(shipped)
            continue
        mine = [trigger for trigger in mine if trigger is not kept]
        if kept["type"] != shipped["type"]:
            merged.append(kept)  # not the package's trigger any more
        else:
            merged.append({
                **shipped, "enabled": True,  # what leaving it out means (TriggerDefinition)
                **{key: kept[key] for key in _SET_UP_HERE if key in kept},
            })
    return merged + mine
