"""Board API handlers.

Check order for every resource: session (endpoint decorator) -> project membership (404)
-> permission (403) -> archive (409) -> request body / values (400) -> domain rules (409).
"""
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count, Q
from django.http import JsonResponse

from core.http import APIError, body, endpoint, no_content, page, query, text
from board import services as svc
from board.models import Comment, Membership, Project, Task, TaskEvent


def record(task, actor, kind, data):
    TaskEvent.objects.create(task=task, actor=actor, kind=kind, data=data)


@endpoint("GET", "POST")
def projects(request):
    if request.method == "GET":
        query(request)
        queryset = Project.objects.filter(memberships__user=request.user).order_by("-created_at", "-id")
        return page(request, queryset, svc.project_data)
    data = body(request, {"name", "description"}, {"name"})
    name = text(data["name"], 100)
    description = text(data.get("description", ""), 2000, blank=True)
    with transaction.atomic():
        project = Project.objects.create(name=name, description=description, owner=request.user)
        Membership.objects.create(project=project, user=request.user, role="owner")
    return JsonResponse(svc.project_data(project), status=201)


@endpoint("GET", "PATCH")
def project_detail(request, project_id):
    if request.method == "GET":
        return JsonResponse(svc.project_data(svc.load_project(request.user, project_id)))
    with transaction.atomic():
        project = svc.load_project(request.user, project_id, lock=True)
        svc.require_owner(project, request.user)
        data = body(request, {"name", "description", "archived"})
        if not data:
            raise APIError("invalid_fields")
        values = {}
        if "name" in data:
            values["name"] = text(data["name"], 100)
        if "description" in data:
            values["description"] = text(data["description"], 2000, blank=True)
        if "archived" in data:
            if type(data["archived"]) is not bool:
                raise APIError("invalid_value")
            values["archived"] = data["archived"]
        changed = [field for field, value in values.items() if getattr(project, field) != value]
        for field in changed:
            setattr(project, field, values[field])
        if changed:
            project.save(update_fields=changed)
    return JsonResponse(svc.project_data(project))


@endpoint("GET", "POST")
def members(request, project_id):
    if request.method == "GET":
        project = svc.load_project(request.user, project_id)
        query(request)
        queryset = Membership.objects.filter(project=project).select_related("user").order_by("user_id")
        return page(request, queryset, svc.member_data)
    with transaction.atomic():
        project = svc.load_project(request.user, project_id, lock=True)
        svc.require_owner(project, request.user)
        svc.require_active(project)
        data = body(request, {"username"}, {"username"})
        username = data["username"]
        if not isinstance(username, str) or not username:
            raise APIError("invalid_value")
        user = User.objects.filter(username=username).first()
        if user is None:
            raise APIError("user_not_found", 404)
        if Membership.objects.filter(project=project, user=user).exists():
            raise APIError("membership_exists", 409)
        membership = Membership.objects.create(project=project, user=user, role="member")
    return JsonResponse(svc.member_data(membership), status=201)


@endpoint("DELETE")
def member_detail(request, project_id, user_id):
    with transaction.atomic():
        project = svc.load_project(request.user, project_id, lock=True)
        svc.require_owner(project, request.user)
        svc.require_active(project)
        membership = None
        if svc.exists_id(user_id):
            membership = Membership.objects.filter(project=project, user_id=user_id).first()
        if membership is None:
            raise APIError("not_found", 404)
        if membership.user_id == project.owner_id:
            raise APIError("owner_required", 409)
        if Task.objects.filter(project=project, assignee_id=user_id).exists():
            raise APIError("member_in_use", 409)
        membership.delete()
    return no_content()


@endpoint("GET", "POST")
def tasks(request, project_id):
    if request.method == "GET":
        project = svc.load_project(request.user, project_id)
        query(request, {"status", "priority", "assignee_id", "q", "overdue"})
        queryset = svc.task_filters(request, Task.objects.filter(project=project)).order_by("-created_at", "-id")
        return page(request, queryset, svc.task_data)
    with transaction.atomic():
        project = svc.load_project(request.user, project_id, lock=True)
        svc.require_active(project)
        data = body(request, {"title", "description", "priority", "assignee_id", "due_date"}, {"title"})
        title = text(data["title"], 200)
        description = text(data.get("description", ""), 10000, blank=True)
        priority = svc.choice(data.get("priority", "medium"), svc.PRIORITIES)
        due_date = svc.due_date(data.get("due_date"))
        assignee_id = svc.assignee(project, data.get("assignee_id"))
        task = Task.objects.create(
            project=project, title=title, description=description, reporter=request.user,
            assignee_id=assignee_id, priority=priority, due_date=due_date,
        )
        record(task, request.user, "task_created", {})
    return JsonResponse(svc.task_data(task), status=201)


@endpoint("GET")
def summary(request, project_id):
    project = svc.load_project(request.user, project_id)
    if request.GET:
        raise APIError("invalid_query")
    counts = Task.objects.filter(project=project).aggregate(
        total=Count("id"),
        overdue=Count("id", filter=svc.overdue_filter()),
        **{status: Count("id", filter=Q(status=status)) for status in svc.STATUSES},
    )
    return JsonResponse({
        "total": counts["total"],
        "by_status": {status: counts[status] for status in svc.STATUSES},
        "overdue": counts["overdue"],
    })


@endpoint("GET", "PATCH", "DELETE")
def task_detail(request, task_id):
    if request.method == "GET":
        return JsonResponse(svc.task_data(svc.load_task(request.user, task_id)))
    if request.method == "DELETE":
        with transaction.atomic():
            task = svc.load_task(request.user, task_id, lock=True)
            if request.user.pk not in (task.project.owner_id, task.reporter_id):
                raise APIError("forbidden", 403)
            svc.require_active(task.project)
            task.delete()
        return no_content()
    with transaction.atomic():
        task = svc.load_task(request.user, task_id, lock=True)
        svc.require_active(task.project)
        data = body(request, {"title", "description", "priority", "assignee_id", "due_date"})
        if not data:
            raise APIError("invalid_fields")
        values = {}
        if "title" in data:
            values["title"] = text(data["title"], 200)
        if "description" in data:
            values["description"] = text(data["description"], 10000, blank=True)
        if "priority" in data:
            values["priority"] = svc.choice(data["priority"], svc.PRIORITIES)
        if "due_date" in data:
            values["due_date"] = svc.due_date(data["due_date"])
        if "assignee_id" in data:
            values["assignee_id"] = svc.assignee(task.project, data["assignee_id"])
        changes = {}
        for field, new in values.items():
            old = getattr(task, field)
            if old != new:
                changes[field] = {"old": old, "new": new}
        if changes:
            for field, change in changes.items():
                setattr(task, field, change["new"])
            task.save()
            # History stores plain JSON values: dates as ISO strings.
            if "due_date" in changes:
                changes["due_date"] = {
                    key: value.isoformat() if value else None for key, value in changes["due_date"].items()
                }
            record(task, request.user, "task_updated", {"changes": changes})
    return JsonResponse(svc.task_data(task))


@endpoint("POST")
def transition(request, task_id):
    with transaction.atomic():
        task = svc.load_task(request.user, task_id, lock=True)
        svc.require_active(task.project)
        data = body(request, {"status"}, {"status"})
        target = svc.choice(data["status"], svc.STATUSES)
        if target not in svc.TRANSITIONS[task.status]:
            raise APIError("invalid_transition", 409)
        previous, task.status = task.status, target
        task.save()
        record(task, request.user, "status_changed", {"from": previous, "to": target})
    return JsonResponse(svc.task_data(task))


@endpoint("GET", "POST")
def comments(request, task_id):
    if request.method == "GET":
        task = svc.load_task(request.user, task_id)
        query(request)
        return page(request, Comment.objects.filter(task=task).order_by("created_at", "id"), svc.comment_data)
    with transaction.atomic():
        task = svc.load_task(request.user, task_id, lock=True)
        svc.require_active(task.project)
        data = body(request, {"text"}, {"text"})
        comment = Comment.objects.create(task=task, author=request.user, text=text(data["text"], 2000))
        record(task, request.user, "comment_added", {"comment_id": comment.pk})
    return JsonResponse(svc.comment_data(comment), status=201)


@endpoint("GET")
def history(request, task_id):
    task = svc.load_task(request.user, task_id)
    query(request)
    return page(request, TaskEvent.objects.filter(task=task).order_by("created_at", "id"), svc.event_data)
