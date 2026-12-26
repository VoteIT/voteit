from logging import getLogger

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.urls import NoReverseMatch
from django.urls import Resolver404
from django.urls import resolve
from django.urls import reverse
from rest_framework.test import APITestCase

from voteit.core.rest_api.router import router
from voteit.token_api import router as token_router


User = get_user_model()

logger = getLogger(__name__)


class RouterTests(APITestCase):
    fixtures = ["meeting_test_fixture"]

    @classmethod
    def setUpTestData(cls):
        cls.participant = User.objects.get(username="participant")

    def get_urls(self):
        for prefix, viewset, basename in router.registry:
            try:
                yield basename, viewset, reverse(basename + "-list")
            except NoReverseMatch:
                logger.warning(f"No reverse url match for {basename + '-list'}")

    def test_default_list_causes_no_exceptions(self):
        self.client.force_login(self.participant)
        for basename, viewset, url in self.get_urls():
            response = self.client.get(url)
            status = getattr(viewset, "expected_default_http_status", 200)
            data = response.json()
            self.assertEqual(
                status,
                response.status_code,
                f"API view {basename} must return HTTP 200. Class: {viewset.__module__}.{viewset.__name__}.\n{data}",
            )


class FormatSuffixTests(SimpleTestCase):
    def test_suffixed_urls_do_not_resolve(self):
        for url in (
            "/api/health",
            "/api/meetings/1",
            "/token-api/meeting",
            "/token-api/invites/1/add-roles",
        ):
            with self.subTest(url=url):
                resolve(f"{url}/")
                with self.assertRaises(Resolver404):
                    resolve(f"{url}.json")

    def test_no_route_takes_a_format(self):
        for name, urls in (("api", router.urls), ("token-api", token_router.urls)):
            self.assertTrue(urls)
            for url in urls:
                with self.subTest(router=name, url=str(url.pattern)):
                    self.assertNotIn("format", url.pattern.regex.groupindex)
