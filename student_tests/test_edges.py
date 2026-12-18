from datetime import timedelta

from django.utils import timezone

from acceptance.base import APICase


class EdgeCaseTests(APICase):
    def setUp(self):
        super().setUp()
        self.p = self.project()
        self.add_member(self.p)
        self.url = f'/api/projects/{self.p["id"]}/tasks/'

    def test_huge_ids_in_path_return_404(self):
        for url in ("/api/projects/99999999999999999999999/", "/api/tasks/99999999999999999999999/",
                    f'/api/projects/{self.p["id"]}/members/99999999999999999999999/'):
            with self.subTest(url=url):
                method = "DELETE" if "members" in url else "GET"
                self.api(method, url, status=404, error="not_found")

    def test_overdue_false_includes_tasks_without_due_date(self):
        past = (timezone.now().date() - timedelta(days=3)).isoformat()
        late = self.task(self.p, due_date=past)
        free = self.task(self.p)
        self.assert_page(self.api("GET", self.url, {"overdue": "false"}), [free["id"]])
        self.assert_page(self.api("GET", self.url, {"overdue": "true"}), [late["id"]])

    def test_history_stores_due_date_as_string(self):
        task = self.task(self.p, due_date="2030-05-20")
        self.api("PATCH", self.task_url(task), {"due_date": "2030-06-01", "priority": "high"})
        data = self.events(task)[-1]["data"]
        self.assertEqual(data, {"changes": {
            "due_date": {"old": "2030-05-20", "new": "2030-06-01"},
            "priority": {"old": "medium", "new": "high"}}})

    def test_denied_requests_leave_no_trace(self):
        task = self.task(self.p)
        self.as_user(self.member)
        self.api("DELETE", self.task_url(task), status=403, error="forbidden")
        self.as_user(self.outsider)
        self.api("POST", self.task_url(task, "comments/"), {"text": "x"}, status=404, error="not_found")
        self.as_user(self.owner)
        self.assertEqual(self.api("GET", self.task_url(task)), task)
        self.assertEqual(self.api("GET", self.task_url(task, "comments/"))["count"], 0)
        self.assertEqual(len(self.events(task)), 1)

    def test_summary_rejects_query_parameters(self):
        self.api("GET", f'/api/projects/{self.p["id"]}/summary/', {"page": 1}, status=400, error="invalid_query")

    def test_archived_project_denies_non_owner_before_archive_conflict(self):
        self.api("PATCH", f'/api/projects/{self.p["id"]}/', {"archived": True})
        self.as_user(self.member)
        self.api("POST", f'/api/projects/{self.p["id"]}/members/', {"username": "outsider"}, status=403, error="forbidden")

    def test_huge_assignee_id_is_invalid_assignee(self):
        self.api("POST", self.url, {"title": "T", "assignee_id": 10 ** 30}, status=400, error="invalid_assignee")
