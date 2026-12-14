"""P1 regression tests: real auth dependencies, routes and persisted job recovery."""
import json
import unittest
from datetime import timedelta
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import _resolve, current_user
from app.api.routes import assets, update
from app.core.config import settings
from app.db import Base, get_db, utcnow
from app.models import Asset, Character, ItemType, UpdateJob, User, UserSession
from app.schemas import AssetPatch, BulkTags
from app.security import sign_device
from app.services import assets_query, jobs
from app.services.filter import FilterError, compile_filter, parse


class P1Tests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = self.factory()
        self.user = User(display_name='test')
        self.db.add(self.user)
        self.db.flush()
        self.chars = [Character(user_id=self.user.id, character_id=100+i, name=f'c{i}', device_id=f'd{i}') for i in range(2)]
        self.db.add_all(self.chars)
        self.db.flush()
        self.db.add(ItemType(type_id=1, name='item'))
        self.asset = Asset(character_id=self.chars[1].id, item_id=42, type_id=1, quantity=1, location_id=999, location_type='station')
        self.db.add(self.asset)
        self.db.commit()
        self.user._device_id = 'd0'
        self.app = FastAPI()
        self.app.include_router(assets.router)
        self.app.include_router(update.router)
        self.app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.db.close()
        self.engine.dispose()

    def login_override(self):
        self.app.dependency_overrides[current_user] = lambda: self.user

    def test_session_requires_valid_device_and_server_age(self):
        """设备绑定是可选严格模式（DEVICE_BINDING=1）时才成立。"""
        row = UserSession(id='session', user_id=self.user.id, device_id='d0')
        self.db.add(row)
        self.db.commit()

        saved = settings.device_binding
        settings.device_binding = True
        try:
            for device in (None, 'tampered', sign_device('d1')):
                self.assertIsNone(_resolve(self.db, row.id, device)[0])
            self.assertIsNotNone(_resolve(self.db, row.id, sign_device('d0'))[0])
            row.created_at = utcnow() - timedelta(seconds=settings.session_max_age + 1)
            self.db.commit()
            self.assertEqual(_resolve(self.db, row.id, sign_device('d0'))[2], 'expired')
        finally:
            settings.device_binding = saved

    def test_mock_login_route_is_absent_when_mock_disabled(self):
        """生产（MOCK_MODE=0）里这条路由根本不该注册，而不是回 403。"""
        from fastapi import APIRouter

        from app.api.routes import auth as auth_routes

        def paths(router):
            return {getattr(r, "path", "") for r in router.routes}

        enabled = APIRouter()
        auth_routes.register_mock_login(enabled, True)
        self.assertIn("/auth/mock", paths(enabled))

        disabled = APIRouter()
        auth_routes.register_mock_login(disabled, False)
        self.assertNotIn("/auth/mock", paths(disabled))

    def test_demo_data_is_not_seeded_when_mock_disabled(self):
        from unittest.mock import patch

        from app.api.routes import auth as auth_routes
        from app.services import mock

        with patch.object(auth_routes.settings, "mock_mode", False), \
                patch.object(mock, "seed") as seed:
            auth_routes._ensure_demo_data(self.db)
            seed.assert_not_called()

    def test_patch_blocks_other_device_even_when_no_visible_characters(self):
        self.login_override()
        url = f'/api/assets/{self.asset.id}'
        self.assertEqual(self.client.patch(url, json={'tags': 'x'}).status_code, 403)
        self.user._device_id = 'empty'
        self.assertEqual(self.client.patch(url, json={'tags': 'x'}).status_code, 403)
        self.user._device_id = 'd1'
        self.assertEqual(self.client.patch(url, json={'tags': ' x，x '}).status_code, 200)
        self.assertEqual(self.asset.tags, 'x')

    def test_bulk_validation_is_422(self):
        self.login_override()
        for payload in ({'asset_ids': ['bad'], 'tags': 'x'},
                        {'asset_ids': [self.asset.id], 'tags': 'x'*33},
                        {'asset_ids': [self.asset.id], 'tags': 'x', 'mode': 'typo'}):
            self.assertEqual(self.client.post('/api/assets/tags', json=payload).status_code, 422)
        with self.assertRaises(ValueError):
            AssetPatch(tags=','.join(str(i) for i in range(21)))

    def test_location_fallback_list_and_export(self):
        q = assets_query.AssetQuery(character_ids=[self.chars[1].id], collapse=False)
        self.assertIn('999', assets_query.fetch_assets(self.db, q)[0]['location'])
        self.assertIn('999', list(assets_query.iter_export_rows(self.db, q))[0]['location'])

    def test_job_endpoints_require_login_and_ownership(self):
        handle = jobs.create_job(self.db, self.chars[0].id, ['assets'])
        try:
            for suffix in ('', '/events'):
                url = f'/api/update/{handle.id}{suffix}'
                self.assertEqual(self.client.get(url).status_code, 401)
                self.login_override()
                self.user._device_id = 'd1'
                self.assertEqual(self.client.get(url).status_code, 403)
                self.app.dependency_overrides.pop(current_user)
            self.login_override()
            self.user._device_id = 'd0'
            self.assertEqual(self.client.get(f'/api/update/{handle.id}').status_code, 200)
        finally:
            jobs.REGISTRY.pop(handle.id, None)

    def test_recovery_preserves_scope_force_and_recent_running(self):
        handle = jobs.create_job(self.db, [c.id for c in self.chars], ['assets'], force=True)
        row = self.db.get(UpdateJob, handle.id)
        row.status, row.locked_by, row.heartbeat_at = 'running', 'old-worker', utcnow()
        self.db.commit()
        try:
            with patch.object(jobs, 'start_job') as start:
                result = jobs.resume_pending(self.factory)
                self.assertEqual(result['interrupted'], 1)
                self.assertEqual(start.call_args.args, (handle.id, [c.id for c in self.chars], True))
            self.db.expire_all()
            self.assertEqual(self.db.get(UpdateJob, handle.id).status, 'queued')
        finally:
            jobs.REGISTRY.pop(handle.id, None)

    def test_periodic_recovery_and_dedup(self):
        handle = jobs.create_job(self.db, self.chars[0].id, ['assets'])
        try:
            duplicate = jobs.create_job(self.db, self.chars[0].id, ['assets'])
            self.assertEqual(handle.id, duplicate.id)
            row = self.db.get(UpdateJob, handle.id)
            row.status = 'running'
            row.heartbeat_at = utcnow() - timedelta(minutes=6)
            self.db.commit()
            with patch.object(jobs, 'start_job'):
                self.assertEqual(jobs.resume_pending(self.factory, startup=False)['interrupted'], 1)
            with patch.object(jobs, 'QUEUE_LIMIT', 1):
                with self.assertRaises(jobs.JobQueueFull):
                    jobs.create_job(self.db, self.chars[1].id, ['assets'])
        finally:
            jobs.REGISTRY.pop(handle.id, None)

    def test_atomic_claim_prevents_duplicate_run(self):
        handle = jobs.create_job(self.db, self.chars[0].id, [])
        try:
            jobs._run(handle.id, [self.chars[0].id], False, self.factory)
            with patch.object(jobs, '_persist_status') as persist:
                jobs._run(handle.id, [self.chars[0].id], False, self.factory)
                persist.assert_not_called()
        finally:
            jobs.REGISTRY.pop(handle.id, None)

    def test_queue_is_single_consumer_and_submission_is_deduplicated(self):
        import threading
        first_started = threading.Event()
        release = threading.Event()
        second_started = threading.Event()
        completed = threading.Event()

        def execute(job_id, factory):
            try:
                if job_id == "p1-first":
                    first_started.set()
                    release.wait(3)
                else:
                    second_started.set()
            finally:
                with jobs.QUEUE_LOCK:
                    jobs.SUBMITTED.discard(job_id)
                if job_id == "p1-second":
                    completed.set()

        with patch.object(jobs, "_execute_queued", side_effect=execute) as run:
            try:
                jobs.start_job("p1-first", None, False, self.factory)
                self.assertTrue(first_started.wait(2))
                jobs.start_job("p1-first", None, False, self.factory)
                jobs.start_job("p1-second", None, False, self.factory)
                self.assertFalse(second_started.wait(0.05))
                release.set()
                self.assertTrue(completed.wait(2))
                self.assertEqual(run.call_count, 2)
            finally:
                release.set()
                completed.wait(2)

    def test_filter_rejects_malformed_values_and_limits(self):
        bad = [
            {'field': 'quantity', 'op': 'between', 'value': [1]},
            {'field': 'quantity', 'op': 'eq', 'value': 'x'},
            {'field': 'quantity', 'op': 'eq', 'value': float('inf')},
            {'op': 'and', 'children': 'x'},
            {'op': 'and', 'children': [1]},
            {'field': 'name', 'op': 'in', 'value': ['x']*501},
        ]
        deep = {'field': 'name', 'op': 'eq', 'value': 'x'}
        for _ in range(15):
            deep = {'op': 'and', 'children': [deep]}
        bad.append(deep)
        for value in bad:
            with self.subTest(value=str(value)[:90]), self.assertRaises(FilterError):
                compile_filter(parse(value))
