"""Task plugin DB synchronization helpers."""

from __future__ import annotations

from typing import Sequence

from flocks.utils.log import Log

from .plugin_models import TaskSpec

log = Log.create(service="task.plugin.sync")


async def upsert_task_specs(specs: Sequence[TaskSpec]) -> int:
    from flocks.task.manager import TaskManager
    from flocks.task.models import (
        ExecutionMode,
        RetryConfig,
        SchedulerMode,
        SchedulerStatus,
        TaskPriority,
        TaskScheduler,
        TaskSource,
        TaskTrigger,
        validate_cron_expression,
    )
    from flocks.task.scheduler import TaskScheduler as SchedulerLoop
    from flocks.task.store import TaskStore

    await TaskStore.init()
    created = 0

    for spec in specs:
        try:
            priority = TaskPriority(spec.priority)
        except ValueError:
            priority = TaskPriority.NORMAL
        try:
            exec_mode = ExecutionMode(spec.execution_mode)
        except ValueError:
            exec_mode = ExecutionMode.AGENT

        existing = await TaskStore.get_scheduler_by_dedup_key(spec.dedup_key)
        normalized_cron = None
        if spec.task_type == "scheduled" and spec.cron:
            try:
                normalized_cron = validate_cron_expression(spec.cron)
            except ValueError as exc:
                # On invalid cron, skip the whole spec to avoid partial updates
                # where title/tags change but trigger settings stay stale.
                log.warn(
                    "task.plugin.invalid_cron",
                    {
                        "action": "skipped_entire_spec",
                        "dedup_key": spec.dedup_key,
                        "cron": spec.cron,
                        "error": str(exc),
                    },
                )
                continue
        if existing is not None:
            existing.title = spec.title
            existing.description = spec.description
            existing.priority = priority
            existing.execution_mode = exec_mode
            existing.agent_name = spec.agent_name
            existing.source = TaskSource(
                source_type="scheduled_trigger",
                user_prompt=spec.user_prompt,
            )
            existing.context = spec.context
            existing.tags = spec.tags
            if spec.task_type == "scheduled" and normalized_cron:
                existing.mode = SchedulerMode.CRON
                existing.trigger = TaskTrigger(
                    cron=normalized_cron,
                    timezone=spec.timezone,
                    cron_description=spec.cron_description,
                    next_run=SchedulerLoop.compute_next_run(
                        normalized_cron,
                        spec.timezone,
                    ),
                )
            # Not its status.  ``spec.enabled`` is what a new task starts with;
            # after that, whether it runs is the user's: enabled or disabled in
            # the task center, or deleted (kept as ARCHIVED so it does not come
            # back).  This sync runs at every start, so writing the status
            # turned a task the user had enabled off again at the next restart
            # or upgrade.  (A backend from before update_scheduler_definition
            # writes the status back as it was just read.)
            update = getattr(TaskStore, "update_scheduler_definition", TaskStore.update_scheduler)
            await update(existing)
            continue

        if spec.task_type != "scheduled" or not spec.cron:
            log.warn("task.plugin.missing_cron", {"dedup_key": spec.dedup_key})
            continue

        # Into the store as it is to start (TaskManager.create_scheduler always starts a task active).
        manager = TaskManager._instance
        scheduler = TaskScheduler(
            title=spec.title,
            description=spec.description,
            mode=SchedulerMode.CRON,
            status=SchedulerStatus.ACTIVE if spec.enabled else SchedulerStatus.DISABLED,
            priority=priority,
            source=TaskSource(
                source_type="scheduled_trigger",
                user_prompt=spec.user_prompt,
            ),
            trigger=TaskTrigger(
                cron=normalized_cron,
                timezone=spec.timezone,
                cron_description=spec.cron_description,
                next_run=SchedulerLoop.compute_next_run(
                    normalized_cron,
                    spec.timezone,
                ),
            ),
            execution_mode=exec_mode,
            agent_name=spec.agent_name,
            context=spec.context,
            retry=manager._default_retry.model_copy(deep=True) if manager else RetryConfig(),
            tags=spec.tags,
            created_by="system",
            dedup_key=spec.dedup_key,
        )
        if await TaskStore.create_scheduler(scheduler) is None:
            continue  # somebody else's start just did
        created += 1

    log.info("task.plugin.done", {"created": created, "total": len(specs)})
    return created
