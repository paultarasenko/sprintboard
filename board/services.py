"""Access rules, validation and serialization shared by board views."""
import re
from datetime import date

from django.db.models import Q
from django.utils import timezone

from core.http import APIError, positive_id
from board.models import Membership, Project, Task

STATUSES = ("todo", "in_progress", "review", "done")
PRIORITIES = ("low", "medium", "high")
TRANSITIONS = {
    "todo": {"in_progress"},
    "in_progress": {"todo", "review"},
    "review": {"in_progress", "done"},
    "done": {"todo"},
}
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_NUMBER_RE = re.compile(r"[0-9]{1,9}")


MAX_ID = 2 ** 63 - 1  # SQLite INTEGER limit; larger IDs cannot exist


def exists_id(value):
    return value <= MAX_ID


# --- access ---------------------------------------------------------------

def load_project(user, project_id, *, lock=False):
    """Return the project if the user is a member; otherwise the same 404 as for a missing one.

    With lock=True the call must run inside transaction.atomic().
    """
    if not exists_id(project_id):
        raise APIError("not_found", 404)
    queryset = Project.objects.filter(pk=project_id, memberships__user=user)
    if lock:
        queryset = queryset.select_for_update()
    project = queryset.first()
    if project is None:
        raise APIError("not_found", 404)
    return project


def load_task(user, task_id, *, lock=False):
    """Return the task (with its project) if the user is a member of the task's project."""
    if not exists_id(task_id):
        raise APIError("not_found", 404)
    queryset = Task.objects.select_related("project").filter(pk=task_id, project__memberships__user=user)
    if lock:
        queryset = queryset.select_for_update()
    task = queryset.first()
    if task is None:
        raise APIError("not_found", 404)
    return task


def require_owner(project, user):
    if project.owner_id != user.pk:
        raise APIError("forbidden", 403)


def require_active(project):
    if project.archived:
        raise APIError("project_archived", 409)


# --- validation -------------------------------------------------------------

def choice(value, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise APIError("invalid_value")
    return value


def due_date(value):
    if value is None:
        return None
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise APIError("invalid_value")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise APIError("invalid_value")


def assignee(project, value):
    """Return the assignee's user ID or None; the user must belong to the project."""
    if value is None:
        return None
    user_id = positive_id(value)
    if not exists_id(user_id) or not Membership.objects.filter(project=project, user_id=user_id).exists():
        raise APIError("invalid_assignee")
    return user_id


def query_id(raw):
    if not _NUMBER_RE.fullmatch(raw) or int(raw) < 1:
        raise APIError("invalid_query")
    return int(raw)


def task_filters(request, queryset):
    """Validate task-list query parameters and apply them together (logical AND)."""
    params = request.GET
    if "status" in params:
        if params["status"] not in STATUSES:
            raise APIError("invalid_query")
        queryset = queryset.filter(status=params["status"])
    if "priority" in params:
        if params["priority"] not in PRIORITIES:
            raise APIError("invalid_query")
        queryset = queryset.filter(priority=params["priority"])
    if "assignee_id" in params:
        queryset = queryset.filter(assignee_id=query_id(params["assignee_id"]))
    if "q" in params:
        needle = params["q"].strip()
        if not needle or len(needle) > 200:
            raise APIError("invalid_query")
        queryset = queryset.filter(Q(title__icontains=needle) | Q(description__icontains=needle))
    if "overdue" in params:
        if params["overdue"] not in ("true", "false"):
            raise APIError("invalid_query")
        overdue = overdue_filter()
        queryset = queryset.filter(overdue) if params["overdue"] == "true" else queryset.exclude(overdue)
    return queryset


def overdue_filter():
    """Q object: due before today (UTC) and not done. Shared by the list filter and the summary."""
    today = timezone.now().date()
    return Q(due_date__lt=today) & ~Q(status="done")


# --- serialization ------------------------------------------------------------

def iso(value):
    return value.isoformat()


def project_data(project):
    return {
        "id": project.pk, "name": project.name, "description": project.description,
        "owner_id": project.owner_id, "archived": project.archived, "created_at": iso(project.created_at),
    }


def member_data(membership):
    return {"id": membership.user_id, "username": membership.user.username, "role": membership.role}


def task_data(task):
    return {
        "id": task.pk, "project_id": task.project_id, "title": task.title, "description": task.description,
        "reporter_id": task.reporter_id, "assignee_id": task.assignee_id, "priority": task.priority,
        "status": task.status, "due_date": task.due_date.isoformat() if task.due_date else None,
        "created_at": iso(task.created_at), "updated_at": iso(task.updated_at),
    }


def comment_data(comment):
    return {
        "id": comment.pk, "task_id": comment.task_id, "author_id": comment.author_id,
        "text": comment.text, "created_at": iso(comment.created_at),
    }


def event_data(event):
    return {
        "id": event.pk, "task_id": event.task_id, "actor_id": event.actor_id,
        "kind": event.kind, "data": event.data, "created_at": iso(event.created_at),
    }
