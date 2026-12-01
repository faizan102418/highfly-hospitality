from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.routing import APIRoute

from app.backup import require_dedicated_database_backup_ui, router
from app.config import settings
from app.main import app


class BackupAccessTests(TestCase):
    def test_disabled_and_explicit_dedicated_opt_in(self):
        with patch.object(settings, "enable_dedicated_database_backup_ui", False):
            with self.assertRaises(HTTPException) as rejected:
                require_dedicated_database_backup_ui()
        self.assertEqual(rejected.exception.status_code, 403)

        with patch.object(settings, "enable_dedicated_database_backup_ui", True):
            self.assertIsNone(require_dedicated_database_backup_ui())

    def test_every_backup_route_has_the_installation_guard(self):
        routes = [route for route in router.routes if isinstance(route, APIRoute)]
        self.assertEqual(len(routes), 4)
        for route in routes:
            with self.subTest(path=route.path, methods=route.methods):
                self.assertIn(route.path, app.openapi()["paths"])
                self.assertIn(require_dedicated_database_backup_ui, [dep.dependency for dep in route.dependencies])
