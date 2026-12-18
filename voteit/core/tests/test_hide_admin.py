from django.contrib.auth import get_user_model
from django.test import TestCase
from django.test import override_settings


class HideAdminMiddlewareTests(TestCase):
    paths = ["/admin/", "/admin/login/", "/admin/dashboard/"]

    @override_settings(DEBUG=False)
    def test_hidden_from_anonymous_without_debug(self):
        for path in self.paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    @override_settings(DEBUG=True)
    def test_shown_to_anonymous_with_debug(self):
        self.assertEqual(self.client.get("/admin/login/").status_code, 200)

    @override_settings(DEBUG=False)
    def test_hidden_from_logged_in_member_without_debug(self):
        self.client.force_login(get_user_model().objects.create_user(username="member"))
        self.assertEqual(self.client.get("/admin/").status_code, 404)

    @override_settings(DEBUG=False)
    def test_shown_to_staff_without_debug(self):
        staff = get_user_model().objects.create_user(username="staff", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get("/admin/").status_code, 200)
