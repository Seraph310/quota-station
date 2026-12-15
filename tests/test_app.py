"""Focused offscreen interaction tests for this project's own Qt widgets only.

No real desktop window, tray icon, network provider, or production STATE file
is accessed. Optional widget-render artifacts contain synthetic quota values.
"""

from __future__ import annotations

import ctypes
import json
import locale
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

import app as quota_app


LEFT = Qt.MouseButton.LeftButton


def wait_until(predicate, timeout=3000):
    deadline = time.monotonic() + timeout / 1000
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        QTest.qWait(20)
    return True


def snapshot(index, balance):
    return {
        "name": quota_app.NAMES[index], "balance": balance,
        "unit": "%" if index == 0 else ("Credits" if index == 1 else "积分"),
        "subtitle": "本周剩余" if index == 0 else "剩余额度",
        "reset_at": None, "details": [], "updated_at": time.time(),
    }


def write_workbuddy_marker(marker, uid, *, replace=True):
    marker.parent.mkdir(parents=True, exist_ok=True)
    dest = marker.with_suffix('.tmp') if replace else marker
    dest.write_text(json.dumps({'primary': {'uid': uid, 'type': 'personal', 'nickname': 'Same name'}}), 'utf-8')
    if replace:
        dest.replace(marker)


class AppInteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(["quota-station-offscreen-tests"])
        if cls.qt.platformName() != "offscreen":
            raise unittest.SkipTest("Refusing to test against a real desktop Qt backend")
        cls.qt.setQuitOnLastWindowClosed(False)
        quota_app.setup_fonts(cls.qt)
        cls.original_double_interval = cls.qt.doubleClickInterval()
        cls.native_double_interval = (
            int(ctypes.windll.user32.GetDoubleClickTime())
            if os.name == "nt" else cls.original_double_interval
        )
        cls.qt.setDoubleClickInterval(cls.native_double_interval)

    @classmethod
    def tearDownClass(cls):
        cls.qt.setDoubleClickInterval(cls.original_double_interval)

    def setUp(self):
        # Interaction fixtures deliberately contain three synthetic native agents
        # on every OS. Actual platform availability is checked separately.
        native_patch = patch.object(quota_app, 'native_source_keys', return_value=[0, 1, 2])
        native_patch.start()
        self.addCleanup(native_patch.stop)
        self.temporary = tempfile.TemporaryDirectory(prefix=".app-test-", dir=Path(__file__).parent)
        self.addCleanup(self.temporary.cleanup)
        self.state_patch = patch.object(quota_app, "STATE", Path(self.temporary.name))
        self.state_patch.start()
        self.addCleanup(self.state_patch.stop)
        # Suppress tray publication even though the entire Qt backend is offscreen.
        self.tray_show_patch = patch.object(quota_app.QSystemTrayIcon, "show", lambda _self: None)
        self.tray_show_patch.start()
        self.addCleanup(self.tray_show_patch.stop)
        quota_app.atomic_json(quota_app.STATE / 'settings.json', {'language': 'zh-CN'})
        self.station = quota_app.Station(offline=True)
        self.station.poll.stop()
        self.station.clock.stop()
        self.station.show()
        self.qt.processEvents()
        self.station.mini.setFocus()

    def test_codex_credit_reading_fits_card_and_ball_and_preserves_details(self):
        from providers.codex_provider import parse_rate_limits
        station = self.station
        data = {'ordinaryUsageAllowed': False, 'rateLimits': {
            'primary': {'usedPercent': 100, 'windowDurationMins': 300},
            'secondary': {'usedPercent': 25, 'windowDurationMins': 10080},
            'credits': {'hasCredits': True, 'unlimited': False, 'balance': '123456.789'}}}
        station.receive(0, quota_app.validate_snapshot(parse_rate_limits(data)), '')
        self.assertIn('75%', station.details_text(0))
        for language, caption in [('zh-CN', '积分余额'), ('en', 'Credits left')]:
            station.set_language(language)
            for shape in ('card', 'ball'):
                station.set_shape(shape)
                for scale in (0.8, 1.0, 2.0):
                    with self.subTest(language=language, shape=shape, scale=scale):
                        station.set_mini_scale(scale)
                        self.qt.processEvents()
                        field = station.mini.value
                        self.assertEqual(field.text(), '123,456.79')
                        self.assertGreaterEqual(field.width(), field.fontMetrics().horizontalAdvance(field.text()))
                        self.assertEqual(station.mini.unit.text(), caption)
                        self.assertEqual(station.rows[0][2].text(), caption)
                        self.assertTrue(station.rows[0][4].isHidden())
                        self.assertEqual(station.docking.bar.quota_text, '123.5K')
        data['rateLimits']['credits']['balance'] = '0.002'
        station.receive(0, parse_rate_limits(data), '')
        self.assertEqual(station.mini.value.text(), '<0.01')

    def test_antigravity_closed_retains_timestamp_and_marks_cached_reading(self):
        station = self.station
        station.sources[3] = {'id': 3, 'name': 'Antigravity', 'origin': '本机直连',
                              'color': '#5677ad', 'account': '', 'plan': '', 'available': True}
        station.set_source_visible(3, True)
        item = snapshot(3, 60)
        item.update(source='antigravity', unit='%', updated_at=time.time() - 3600,
                    weekly_quotas=[{'model': 'Gemini', 'balance': 60}, {'model': 'Argon', 'balance': 100}])
        item = quota_app.validate_snapshot(item)
        station.receive(3, item, '')
        station.receive(3, None, quota_app.antigravity.OFFLINE_MESSAGE)
        row = station.rows[station.row_keys.index(3)]
        self.assertEqual(row[1].text(), '60%')
        self.assertTrue(row[1].isHidden())
        self.assertEqual([value.text() for _, value in row[0].weekly.readings], ['60%', '100%'])
        self.assertEqual(row[2].text(), '上次读数')
        self.assertEqual(row[3].text(), '1 小时前')
        self.assertEqual(station.snapshots[3]['updated_at'], item['updated_at'])
        with patch.object(quota_app, 'native_source_keys', return_value=[0, 1, 2, 3]):
            restored = quota_app.Station(offline=True)
        try:
            self.assertIn(3, restored.visible_sources)
            self.assertEqual(restored.snapshots[3], item)
        finally:
            restored.poll.stop()
            restored.clock.stop()
            restored.tray.hide()
            restored.close()
            restored.deleteLater()
        station.receive(3, None, quota_app.antigravity.NO_ACCOUNT_MESSAGE)
        self.assertNotIn(3, station.snapshots)

    def test_weekly_pair_fits_both_shapes_and_languages_and_switches_back(self):
        from tests.test_antigravity import quotas
        station = self.station
        station.sources[3] = {'id': 3, 'name': 'Antigravity', 'origin': '本机直连',
                              'color': '#5677ad', 'account': '', 'plan': '', 'available': True}
        station.set_source_visible(3, True)
        station.receive(3, quota_app.antigravity.normalize(quotas(), 'demo@example.test'), '')
        station.active = station.visible_sources.index(3)
        for lang in ('zh-CN', 'en'):
            station.set_language(lang)
            for shape in ('card', 'ball'):
                station.set_shape(shape)
                for scale in (0.8, 1.0, 2.0):
                    station.set_mini_scale(scale)
                    self.qt.processEvents()
                    with self.subTest(lang=lang, shape=shape, scale=scale):
                        self.assertTrue(station.mini.value.isHidden())
                        self.assertTrue(station.mini.weekly.isVisible())
                        self.assertEqual([v.text() for _, v in station.mini.weekly.readings], ['42%', '80%'])
                        for name, value in station.mini.weekly.readings:
                            for field in (name, value):
                                self.assertGreaterEqual(field.width(), field.fontMetrics().horizontalAdvance(field.text()))
                                self.assertGreaterEqual(field.height(), field.fontMetrics().height())
                        parts = (station.mini.name, station.mini.weekly, station.mini.unit, station.mini.dots)
                        for above, below in zip(parts, parts[1:]):
                            self.assertLess(above.geometry().bottom(), below.geometry().top())
        station.set_language('zh-CN')
        station.expand()
        self.qt.processEvents()
        self.assertGreaterEqual(station.row_scroll.height(), station.row_scroll.widget().sizeHint().height())
        self.assertLess(station.row_scroll.geometry().bottom(), station.last_updated.geometry().top())
        station.collapse()
        station.active = 0
        station.render()
        self.assertTrue(station.mini.weekly.isHidden())
        self.assertFalse(station.mini.value.isHidden())

    def test_antigravity_moves_from_separate_to_shared_pool_and_keeps_cached_value(self):
        from tests.test_antigravity import quotas, shared_quotas
        station = self.station
        station.sources[3] = {'id': 3, 'name': 'Antigravity', 'origin': '本机直连',
                              'color': '#5677ad', 'account': '', 'plan': '', 'available': True}
        station.set_source_visible(3, True)
        station.active = station.visible_sources.index(3)
        station.receive(3, quota_app.antigravity.normalize(quotas(), 'demo@example.test'), '')
        self.assertTrue(station.mini.weekly.isVisible())
        shared = quota_app.antigravity.normalize(shared_quotas(.58), 'demo@example.test', now=time.time() - 3600)
        station.receive(3, shared, '')
        self.qt.processEvents()
        self.assertTrue(station.mini.weekly.isHidden())
        self.assertTrue(station.mini.value.isVisible())
        self.assertEqual(station.mini.value.text(), '58%')
        self.assertEqual(station.mini.unit.text(), '本周剩余')
        row = station.rows[station.row_keys.index(3)]
        self.assertTrue(row[0].weekly.isHidden())
        self.assertEqual(row[4].value(), 580)
        self.assertEqual(station.docking.bar.percent, 58)
        for lang in ('en', 'zh-CN'):
            station.set_language(lang)
            self.assertEqual(station.mini.unit.text(), 'Weekly remaining' if lang == 'en' else '本周剩余')
            for shape in ('card', 'ball'):
                station.set_shape(shape)
                for scale in (.8, 1, 2):
                    station.set_mini_scale(scale)
                    self.qt.processEvents()
                    with self.subTest(lang=lang, shape=shape, scale=scale):
                        self.assertEqual(station.mini.value.font().pixelSize(), round(29 * scale))
                        unit = station.mini.unit
                        self.assertGreaterEqual(unit.width(), unit.fontMetrics().horizontalAdvance(unit.text()))
        station.receive(3, None, quota_app.antigravity.OFFLINE_MESSAGE)
        self.assertEqual(station.mini.value.text(), '58%')
        self.assertEqual(station.mini.unit.text(), '上次读数')
        self.assertEqual(station.snapshots[3]['updated_at'], shared['updated_at'])
        station.receive(3, None, quota_app.antigravity.NO_ACCOUNT_MESSAGE)
        self.assertNotIn(3, station.snapshots)

    def test_antigravity_display_menu_switches_windows_and_survives_restart(self):
        from tests.test_antigravity import shared_quotas
        station = self.station
        station.sources[3] = {'id': 3, 'name': 'Antigravity', 'origin': '本机直连',
                              'color': '#5677ad', 'account': '', 'plan': '', 'available': True}
        station.set_source_visible(3, True)
        station.active = station.visible_sources.index(3)
        data = quota_app.antigravity.normalize(shared_quotas(.58), 'demo@example.test')
        station.receive(3, data, '')
        self.assertTrue(station.antigravity_actions['weekly'].isChecked())
        with patch.object(station, 'refresh') as refresh:
            station.antigravity_actions['weekly_5h'].trigger()
            refresh.assert_not_called()
        self.qt.processEvents()
        self.assertTrue(station.mini.value.isHidden())
        self.assertEqual([(n.text(), v.text()) for n, v in station.mini.weekly.readings], [('总额度', '58%'), ('5 小时', '2%')])
        self.assertEqual(station.snapshots[3]['balance'], 58)
        self.assertEqual(station.docking.bar.percent, 58)
        row = station.rows[station.row_keys.index(3)]
        self.assertEqual([v.text() for _, v in row[0].weekly.readings], ['58%', '2%'])
        for lang in ('en', 'zh-CN'):
            station.set_language(lang)
            self.assertEqual(station.antigravity_actions['weekly_5h'].text(), 'Total + 5 hours' if lang == 'en' else '总额度 + 5 小时')
            for shape in ('card', 'ball'):
                station.set_shape(shape)
                for scale in (.8, 1, 2):
                    station.set_mini_scale(scale)
                    self.qt.processEvents()
                    for name, value in station.mini.weekly.readings:
                        for field in (name, value):
                            self.assertGreaterEqual(field.width(), field.fontMetrics().horizontalAdvance(field.text()))
        self.assertEqual(quota_app.read_json(quota_app.STATE / 'settings.json', {})['antigravity_display'], 'weekly_5h')
        with patch.object(quota_app, 'native_source_keys', return_value=[0, 1, 2, 3]):
            restored = quota_app.Station(offline=True)
        try:
            self.assertEqual(restored.antigravity_display, 'weekly_5h')
            self.assertTrue(restored.antigravity_actions['weekly_5h'].isChecked())
        finally:
            restored.poll.stop()
            restored.clock.stop()
            restored.tray.hide()
            restored.close()
            restored.deleteLater()
        station.receive(3, None, quota_app.antigravity.OFFLINE_MESSAGE)
        self.assertEqual(station.mini.unit.text(), '上次读数')
        self.assertEqual(station.snapshots[3]['updated_at'], data['updated_at'])
        station.antigravity_actions['weekly'].trigger()
        self.assertFalse(station.mini.value.isHidden())
        self.assertEqual(station.mini.value.text(), '58%')
        self.assertNotIn('antigravity_display', quota_app.read_json(quota_app.STATE / 'settings.json', {}))

    def tearDown(self):
        self.station.mini.timer.stop()
        self.station.poll.stop()
        self.station.clock.stop()
        self.station.tray.hide()
        self.station.close()
        self.station.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.qt.processEvents()

    def wait_for_click(self):
        # Wait for delivery, not a tight wall-clock margin on busy CI machines.
        QTest.qWait(self.qt.doubleClickInterval() + 100)
        self.assertTrue(wait_until(lambda: not self.station.mini.timer.isActive(), 1500))

    def test_workbuddy_switch_during_request_then_logout(self):
        station = self.station
        station.offline = False
        station.visible_sources = [2]
        started, release = threading.Event(), threading.Event()
        profile = Path(self.temporary.name) / 'workbuddy'
        def read():
            account = quota_app.workbuddy.current_account()
            if account == a:
                started.set()
                release.wait(3)
            value = snapshot(2, 18 if account == a else 0)
            return dict(value, source='workbuddy', account_key=account.key)
        with patch.dict(os.environ, WORKBUDDY_HOME=str(profile)), \
             patch.object(quota_app.workbuddy, 'fetch', side_effect=read):
            try:
                marker = quota_app.workbuddy.account_snapshot_path()
                write_workbuddy_marker(marker, 'alpha')
                a = quota_app.workbuddy.current_account()
                station.workbuddy_watch.start(marker)
                station.workbuddy_account = a
                station.receive(2, dict(snapshot(2, 120), source='workbuddy', account_key=a.key), '')
                station.refresh_native((2,))
                self.assertTrue(started.wait(1))
                write_workbuddy_marker(marker, 'bravo')
                b = quota_app.workbuddy.current_account()
                self.assertTrue(wait_until(lambda: station.workbuddy_account == b))
                self.assertEqual(station.mini.value.text(), '—')
                self.assertNotIn('2', quota_app.read_json(quota_app.STATE / 'balances.json', {}))
                release.set()
                self.assertTrue(wait_until(lambda: station.snapshots.get(2, {}).get('account_key') == b.key))
                self.assertEqual(station.mini.value.text(), '0')
                marker.unlink()
                self.assertTrue(wait_until(lambda: station.workbuddy_account is None))
                self.assertEqual(station.mini.value.text(), '—')
                self.assertNotIn('2', quota_app.read_json(quota_app.STATE / 'balances.json', {}))
            finally:
                release.set()
                station.workbuddy_watch.stop()
                station.offline = True

    def test_workbuddy_idle_file_events_and_deselection(self):
        profile = Path(self.temporary.name) / 'workbuddy'
        profile.mkdir()
        quota_app.atomic_json(quota_app.STATE / 'settings.json', {'language': 'zh-CN', 'visible_sources': [2]})
        current = quota_app.workbuddy.current_account
        def read():
            return dict(snapshot(2, 18), source='workbuddy', account_key=current().key)
        with patch.dict(os.environ, WORKBUDDY_HOME=str(profile), QUOTA_STATION_DATA_DIR=self.temporary.name), \
             patch.object(quota_app.Station, 'refresh_sources'), \
             patch.object(quota_app.workbuddy, 'current_account', wraps=current) as checks, \
             patch.object(quota_app.workbuddy, 'fetch', side_effect=read) as fetch:
            live = quota_app.Station()
            live.updater.auto_timer.stop()
            try:
                # The file and its immediate directory do not exist on first run.
                marker = quota_app.workbuddy.account_snapshot_path()
                QTest.qWait(450)
                write_workbuddy_marker(marker, 'alpha')
                self.assertTrue(wait_until(lambda: 2 in live.snapshots))
                self.assertEqual(fetch.call_count, 1)

                # Watch an atomic replacement, then an in-place write to its successor.
                for uid, replace in [('bravo', True), ('cello', False)]:
                    old = live.snapshots[2]['account_key']
                    write_workbuddy_marker(marker, uid, replace=replace)
                    self.assertTrue(wait_until(lambda: live.snapshots.get(2, {}).get('account_key') not in (old, None)))
                self.assertEqual(fetch.call_count, 3)
                checks_before_rewrite = checks.call_count
                write_workbuddy_marker(marker, 'cello')
                self.assertTrue(wait_until(lambda: checks.call_count > checks_before_rewrite))
                self.assertEqual(fetch.call_count, 3)

                live.set_source_visible(2, False)
                checks.reset_mock()
                write_workbuddy_marker(marker, 'delta')
                QTest.qWait(350)
                self.assertEqual(checks.call_count, 0)
                self.assertEqual(fetch.call_count, 3)
                live.set_source_visible(2, True)
                self.assertTrue(wait_until(lambda: live.snapshots.get(2, {}).get('account_key') == current().key))
                self.assertEqual(fetch.call_count, 4)

                # The marker predates this subscription. Earlier marker notifications
                # belong to the previous watch, outside the idle measurement.
                checks.reset_mock()
                (marker.parent / 'unrelated.txt').touch()
                QTest.qWait(2500)
                self.assertEqual(checks.call_count, 0)
                self.assertEqual(fetch.call_count, 4)
                self.assertEqual(live.poll.interval(), 300_000)
            finally:
                live.workbuddy_watch.stop()
                live.close()
                live.deleteLater()

    def test_workbuddy_switch_failure_has_only_one_retry(self):
        station = self.station
        station.offline = False
        station.visible_sources = [2]
        station.workbuddy_retry.setInterval(50)
        account = quota_app.workbuddy.Account('second', 'Sample')
        with patch.object(quota_app.workbuddy, 'current_account', return_value=account), \
             patch.object(quota_app.workbuddy, 'fetch', side_effect=RuntimeError('not ready')) as fetch:
            try:
                station.workbuddy_file_changed()
                self.assertTrue(wait_until(lambda: fetch.call_count == 2 and 2 not in station.busy))
                QTest.qWait(250)
                self.assertEqual(fetch.call_count, 2)
                self.assertFalse(station.workbuddy_retry.isActive())
            finally:
                station.offline = True

    def test_workbuddy_cold_start_retries_an_unready_client_once(self):
        profile = Path(self.temporary.name) / 'workbuddy'
        quota_app.atomic_json(quota_app.STATE / 'settings.json', {'language': 'zh-CN', 'visible_sources': [2]})
        with patch.dict(os.environ, WORKBUDDY_HOME=str(profile), QUOTA_STATION_DATA_DIR=self.temporary.name), \
             patch.object(quota_app.Station, 'refresh_sources'):
            write_workbuddy_marker(quota_app.workbuddy.account_snapshot_path(), 'alpha')
            account = quota_app.workbuddy.current_account()
            balance = dict(snapshot(2, 42), source='workbuddy', account_key=account.key)
            with patch.object(quota_app.workbuddy, 'fetch', side_effect=[RuntimeError('client loading'), balance]) as fetch:
                live = quota_app.Station()
                live.workbuddy_retry.setInterval(50)
                live.updater.auto_timer.stop()
                try:
                    self.assertTrue(wait_until(lambda: live.snapshots.get(2) == balance))
                    self.assertEqual(fetch.call_count, 2)
                    self.assertFalse(live.workbuddy_retry.isActive())
                finally:
                    live.workbuddy_watch.stop()
                    live.close()
                    live.deleteLater()

    def test_workbuddy_startup_drops_old_cache_before_first_render(self):
        a = quota_app.workbuddy.Account('current', 'Sample')
        cache = quota_app.STATE / 'balances.json'
        for old in (snapshot(2, 55), dict(snapshot(2, 60), source='workbuddy', account_key='previous')):
            quota_app.atomic_json(cache, {'1': snapshot(1, 9), '2': old})
            with patch.dict(os.environ, WORKBUDDY_HOME=self.temporary.name, QUOTA_STATION_DATA_DIR=self.temporary.name), \
                 patch.object(quota_app.workbuddy, 'current_account', return_value=a), \
                 patch.object(quota_app.QTimer, 'singleShot'):
                other = quota_app.Station()
                other.updater.auto_timer.stop()
            try:
                self.assertNotIn(2, other.snapshots)
                self.assertNotIn('2', quota_app.read_json(cache, {}))
                self.assertEqual(other.snapshots[1]['balance'], 9)
            finally:
                other.close()
                other.deleteLater()

    def double_click(self, delay):
        mini = self.station.mini
        QTest.mouseClick(mini, LEFT)
        QTest.qWait(delay)
        # Match Qt's recognized double-click sequence: the second press arrives
        # as MouseButtonDblClick, followed by a release, not a second normal press.
        QTest.mouseDClick(mini, LEFT)
        QTest.mouseRelease(mini, LEFT)

    def drag_resize_grip(self, delta):
        grip = self.station.mini.resize_grip
        self.qt.processEvents()
        start = grip.rect().center()
        destination = grip.mapToGlobal(start) + delta
        QTest.mousePress(grip, LEFT, pos=start)
        event = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(grip.mapFromGlobal(destination)), QPointF(destination),
            Qt.MouseButton.NoButton, LEFT, Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(grip, event)
        self.qt.processEvents()
        QTest.mouseRelease(grip, LEFT, pos=grip.mapFromGlobal(destination))
        self.qt.processEvents()

    def test_single_click_uses_native_interval_and_cycles_once(self):
        self.assertEqual(self.qt.styleHints().mouseDoubleClickInterval(), self.native_double_interval)
        QTest.mouseClick(self.station.mini, LEFT)
        self.assertTrue(self.station.mini.timer.isActive())
        self.assertEqual(self.station.mini.timer.interval(), self.native_double_interval + 30)
        self.assertEqual(self.station.active, 0)
        self.wait_for_click()
        self.assertEqual(self.station.active, 1)
        self.assertFalse(self.station.expanded)

    def test_card_left_and_right_clicks_turn_opposite_ways_and_wrap(self):
        mini = self.station.mini
        for x, expected, direction in ((mini.width() // 4, 2, -1), (mini.width() * 3 // 4, 0, 1)):
            QTest.mouseClick(mini, LEFT, pos=QPoint(x, mini.height() // 2))
            self.wait_for_click()
            self.assertEqual(self.station.active, expected)
            self.assertEqual(mini.page_turn.direction, direction)
            self.assertTrue(mini.page_turn.isVisible())
            self.assertFalse(mini.page_turn.before.isNull())
            self.assertFalse(mini.page_turn.after.isNull())

    def test_double_click_on_both_sides_expands_without_turning(self):
        self.station.cycle(1)
        mini = self.station.mini
        for x in (mini.width() // 4, mini.width() * 3 // 4):
            self.station.collapse()
            position = QPoint(x, mini.height() // 2)
            QTest.mouseClick(mini, LEFT, pos=position)
            QTest.qWait(min(80, max(1, self.native_double_interval // 3)))
            QTest.mouseDClick(mini, LEFT, pos=position)
            QTest.mouseRelease(mini, LEFT, pos=position)
            self.assertTrue(self.station.expanded)
            self.assertEqual(self.station.active, 1)
            self.assertFalse(mini.timer.isActive())
            self.assertFalse(mini.page_turn.isVisible())

    def test_opposite_click_at_interval_boundary_keeps_each_direction(self):
        mini = self.station.mini
        QTest.mouseClick(mini, LEFT, pos=QPoint(mini.width() // 4, mini.height() // 2))
        QTest.qWait(self.native_double_interval + 5)
        QTest.mouseClick(mini, LEFT, pos=QPoint(mini.width() * 3 // 4, mini.height() // 2))
        self.wait_for_click()
        self.assertEqual(self.station.active, 0)
        self.assertEqual(mini.page_turn.direction, 1)

    def test_page_turn_finishes_without_moving_and_reveals_newest_balance(self):
        mini = self.station.mini
        before_geometry = self.station.geometry()
        self.station.receive(1, snapshot(1, 75), '')
        self.station.cycle(1)
        self.assertTrue(mini.page_turn.isVisible())
        self.assertTrue(mini.page_turn.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.station.receive(1, snapshot(1, 0), '')
        QTest.qWait(mini.page_turn.DURATION + 100)
        self.assertFalse(mini.page_turn.isVisible())
        self.assertIsNone(mini.page_turn.before)
        self.assertEqual(self.station.geometry(), before_geometry)
        self.assertEqual(mini.value.text(), '0')

    def test_source_selection_and_resize_cancel_stale_turn_frames(self):
        mini = self.station.mini
        self.station.cycle(1)
        self.assertTrue(mini.page_turn.isVisible())
        self.station.set_source_visible(1, False)
        self.assertFalse(mini.page_turn.isVisible())
        self.assertEqual(self.station.active_key, 0)
        self.station.cycle(1)
        self.assertTrue(mini.page_turn.isVisible())
        self.station.set_mini_scale(1.4)
        self.assertFalse(mini.page_turn.isVisible())
        self.assertEqual(self.station.active_key, 2)

    def test_single_source_and_empty_selection_do_not_animate(self):
        for key in (1, 2):
            self.station.set_source_visible(key, False)
        self.station.cycle(-1)
        self.assertEqual(self.station.active_key, 0)
        self.assertFalse(self.station.mini.page_turn.isVisible())
        self.station.set_source_visible(0, False)
        self.station.cycle(1)
        self.assertIsNone(self.station.active_key)
        self.assertFalse(self.station.mini.page_turn.isVisible())

    def test_ball_keeps_forward_click_without_card_animation(self):
        self.station.set_shape('ball')
        mini = self.station.mini
        QTest.mouseClick(mini, LEFT, pos=QPoint(mini.width() // 4, mini.height() // 2))
        self.wait_for_click()
        self.assertEqual(self.station.active, 1)
        self.assertFalse(mini.page_turn.isVisible())

    def test_two_independent_clicks_keep_both_actions_at_interval_boundary(self):
        QTest.mouseClick(self.station.mini, LEFT)
        # Outside the OS double-click interval but near the extra 30 ms guard.
        QTest.qWait(self.native_double_interval + 5)
        QTest.mouseClick(self.station.mini, LEFT)
        self.wait_for_click()
        self.assertEqual(self.station.active, 2)
        self.assertFalse(self.station.expanded)

    def test_quick_double_click_expands_without_switching_agent(self):
        self.station.cycle(1)
        self.double_click(min(80, max(1, self.native_double_interval // 3)))
        self.assertTrue(self.station.expanded)
        self.assertEqual(self.station.active, 1)
        self.assertFalse(self.station.mini.timer.isActive())
        self.wait_for_click()
        self.assertEqual(self.station.active, 1)

    def test_slow_native_double_click_and_collapse_preserve_agent(self):
        self.station.cycle(2)
        self.double_click(max(1, self.native_double_interval - 40))
        self.assertTrue(self.station.expanded)
        self.assertEqual(self.station.active, 2)
        QTest.mouseClick(self.station.close_button, LEFT)
        self.assertFalse(self.station.expanded)
        self.assertEqual(self.station.active, 2)
        self.assertTrue(self.station.mini.hasFocus())
        self.wait_for_click()
        self.assertEqual(self.station.active, 2)

    def test_double_event_restores_origin_if_timer_was_already_delivered(self):
        # Exercises the defensive rollback separately from OS timing recognition.
        self.station.cycle(1)
        QTest.mouseClick(self.station.mini, LEFT)
        self.wait_for_click()
        self.assertEqual(self.station.active, 2)
        QTest.mouseDClick(self.station.mini, LEFT)
        QTest.mouseRelease(self.station.mini, LEFT)
        self.assertTrue(self.station.expanded)
        self.assertEqual(self.station.active, 1)

    def test_drag_moves_own_widget_without_scheduling_a_click(self):
        mini = self.station.mini
        start = mini.rect().center()
        before = self.station.pos()
        QTest.mousePress(mini, LEFT, pos=start)
        delta = QPoint(max(25, QApplication.startDragDistance() + 5), 18)
        local = QPointF(start + delta)
        global_position = QPointF(mini.mapToGlobal(start) + delta)
        event = QMouseEvent(
            QEvent.Type.MouseMove, local, global_position,
            Qt.MouseButton.NoButton, LEFT, Qt.KeyboardModifier.NoModifier,
        )
        # QTest.mouseMove cannot reliably preserve held buttons on every
        # offscreen platform; send the move only to our own widget explicitly.
        QApplication.sendEvent(mini, event)
        QTest.mouseRelease(mini, LEFT, pos=start)
        self.assertTrue(mini.was_dragged)
        self.assertNotEqual(self.station.pos(), before)
        self.assertFalse(mini.timer.isActive())
        self.wait_for_click()
        self.assertEqual(self.station.active, 0)
        self.assertFalse(self.station.expanded)

    def drag_widget_to(self, widget, destination):
        start = widget.rect().center()
        QTest.mousePress(widget, LEFT, pos=start)
        event = QMouseEvent(
            QEvent.Type.MouseMove, QPointF(widget.mapFromGlobal(destination)), QPointF(destination),
            Qt.MouseButton.NoButton, LEFT, Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(widget, event)
        QTest.mouseRelease(widget, LEFT, pos=widget.mapFromGlobal(destination))
        self.qt.processEvents()

    def test_drag_beyond_either_edge_parks_in_a_twelve_pixel_bar(self):
        area = self.qt.primaryScreen().geometry()
        for side, x in (('left', area.left()), ('right', area.right())):
            with self.subTest(side=side):
                self.station.docking.undock()
                self.station.move(area.center())
                self.drag_widget_to(self.station.mini, QPoint(x, area.center().y()))
                self.assertEqual(self.station.docking.side, side)
                self.assertFalse(self.station.docking.peeked)
                self.assertEqual(self.station.width(), 12)
                self.assertEqual(self.station.height(), 64)
                self.assertTrue(self.station.docking.bar.isVisible())
                self.assertFalse(self.station.mini.isVisible())
                self.assertFalse(self.station.mini.timer.isActive())
                self.assertFalse(self.station.docking.hover_timer.isActive())
                self.assertEqual(self.station.active, 0)
                self.assertTrue(area.contains(self.station.geometry()))

    def test_touching_edge_or_resizing_near_edge_does_not_dock(self):
        area = self.qt.primaryScreen().geometry()
        self.station.move(area.center())
        self.drag_widget_to(self.station.mini, QPoint(area.left() + self.station.mini.width() // 2,
                                                     area.center().y()))
        self.assertIsNone(self.station.docking.side)
        self.station.move(area.right() - self.station.width() + 1, area.center().y())
        self.drag_resize_grip(QPoint(60, 50))
        self.assertIsNone(self.station.docking.side)
        self.assertTrue(area.contains(self.station.geometry()))

    def test_hover_waits_then_peeks_without_activation_and_leaving_tucks(self):
        dock = self.station.docking
        dock.dock('left', self.qt.primaryScreen())
        dock.leave()  # Arm after the original drag release.
        with patch('edge_dock.QCursor.pos', return_value=self.station.geometry().center()), \
                patch.object(self.station, 'activateWindow') as activate, \
                patch.object(self.station, 'raise_') as raise_window:
            dock.enter()
            QTest.qWait(dock.HOVER_DELAY // 2)
            self.assertFalse(dock.peeked)
            QTest.qWait(dock.HOVER_DELAY)
            self.assertTrue(dock.peeked)
            self.assertTrue(self.station.mini.isVisible())
            self.assertTrue(self.station.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
            self.assertTrue(self.station.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
            activate.assert_not_called()
            raise_window.assert_not_called()
        with patch('edge_dock.QCursor.pos', return_value=QPoint(20000, 20000)):
            dock.leave()
            QTest.qWait(dock.HIDE_DELAY // 2)
            self.assertTrue(dock.peeked)
            QTest.qWait(dock.HIDE_DELAY)
            self.assertFalse(dock.peeked)
            self.assertEqual(self.station.width(), 12)

    def test_passing_bar_quickly_does_not_open_it(self):
        dock = self.station.docking
        dock.dock('right', self.qt.primaryScreen())
        dock.leave()
        dock.enter()
        QTest.qWait(80)
        dock.leave()
        QTest.qWait(dock.HOVER_DELAY + 30)
        self.assertFalse(dock.peeked)
        self.assertEqual(self.station.width(), 12)

    def test_bar_drag_repositions_or_detaches_without_switching_source(self):
        dock = self.station.docking
        self.station.cycle(1)
        dock.dock('left', self.qt.primaryScreen(), center_y=250)
        before_y = self.station.y()
        self.drag_widget_to(dock.bar, self.station.geometry().center() + QPoint(0, 70))
        self.assertEqual(dock.side, 'left')
        self.assertEqual(self.station.y(), before_y + 70)
        self.drag_widget_to(dock.bar, self.station.geometry().center() + QPoint(220, 20))
        self.assertIsNone(dock.side)
        self.assertTrue(self.station.mini.isVisible())
        self.assertFalse(self.station.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.wait_for_click()
        self.assertEqual(self.station.active, 1)

    def test_dragging_hover_card_back_detaches_and_double_click_still_expands(self):
        dock = self.station.docking
        dock.dock('right', self.qt.primaryScreen())
        dock.peek()
        self.drag_widget_to(self.station.mini, self.qt.primaryScreen().geometry().center())
        self.assertIsNone(dock.side)
        self.assertFalse(self.station.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        dock.dock('left', self.qt.primaryScreen())
        dock.peek()
        self.double_click(60)
        self.assertTrue(self.station.expanded)
        self.assertIsNone(dock.side)
        self.assertEqual(self.station.active, 0)

    def test_refresh_and_scale_changes_keep_bar_small_and_pinned(self):
        dock = self.station.docking
        dock.dock('right', self.qt.primaryScreen())
        before = self.station.geometry()
        self.station.receive(0, snapshot(0, 55), '')
        self.station.set_mini_scale(1.8)
        self.station.set_shape('ball')
        self.station.render()
        self.qt.processEvents()
        self.assertEqual(self.station.geometry(), before)
        dock.peek()
        self.assertEqual(self.station.mini.value.text(), '55%')
        self.assertEqual(self.station.shape, 'ball')
        self.assertAlmostEqual(self.station.mini.width(), 124 * 1.8, delta=1)
        self.station.collapse()
        self.assertFalse(dock.peeked)
        self.assertEqual(self.station.width(), 12)

    def test_docked_position_restores_collapsed_even_if_saved_while_peeking(self):
        dock = self.station.docking
        self.station.set_mini_scale(1.3)
        dock.dock('right', self.qt.primaryScreen(), center_y=300)
        dock.peek()
        self.station.save_settings()
        restored = quota_app.Station(offline=True)
        try:
            restored.poll.stop()
            restored.clock.stop()
            restored.show()
            self.qt.processEvents()
            self.assertEqual(restored.docking.side, 'right')
            self.assertFalse(restored.docking.peeked)
            self.assertEqual(restored.docking.center_y, 300)
            self.assertEqual(restored.width(), 12)
            self.assertEqual(restored.mini_scale, 1.3)
        finally:
            restored.tray.hide()
            restored.close()
            restored.deleteLater()

    def test_hidden_dock_cannot_reopen_from_pending_hover(self):
        dock = self.station.docking
        dock.dock('left', self.qt.primaryScreen())
        dock.leave()
        dock.enter()
        self.station.hide()
        QTest.qWait(dock.HOVER_DELAY + 30)
        dock.peek()
        self.assertFalse(self.station.isVisible())
        self.assertFalse(dock.peeked)
        self.station.reveal()
        self.assertTrue(self.station.isVisible())
        self.assertTrue(dock.peeked)

    def test_popup_and_page_turn_finish_before_hover_card_hides(self):
        dock = self.station.docking
        dock.dock('left', self.qt.primaryScreen())
        dock.peek()
        with patch('edge_dock.QCursor.pos', return_value=QPoint(20000, 20000)):
            with patch.object(QApplication, 'activePopupWidget', return_value=self.station.menu):
                dock._hide_timeout()
                self.assertTrue(dock.peeked)
            self.station.cycle(1)
            dock._hide_timeout()
            self.assertTrue(dock.peeked)
            self.station.mini.page_turn.finish()
            dock._hide_timeout()
            self.assertFalse(dock.peeked)

    def test_removed_screen_and_invalid_saved_dock_recover_on_screen(self):
        dock = self.station.docking
        dock.restore({'side': 'right', 'screen': 'removed-display', 'center_y': 99999})
        self.assertTrue(self.qt.primaryScreen().geometry().contains(self.station.geometry()))
        self.assertEqual(dock.screen_name, self.qt.primaryScreen().name())
        dock.undock()
        for saved in ([], {'side': 'top', 'center_y': 100}, {'side': 'left', 'center_y': 'bad'},
                      {'side': 'right', 'center_y': float('nan')}):
            dock.restore(saved)
            self.assertIsNone(dock.side)

    def test_keyboard_switch_expand_and_escape_preserve_platform(self):
        mini = self.station.mini
        QTest.keyClick(mini, Qt.Key.Key_Left)
        self.assertEqual(self.station.active, 2)
        QTest.keyClick(mini, Qt.Key.Key_Right)
        self.assertEqual(self.station.active, 0)
        QTest.keyClick(mini, Qt.Key.Key_Right)
        QTest.keyClick(mini, Qt.Key.Key_Return)
        self.assertTrue(self.station.expanded)
        self.assertEqual(self.station.active, 1)
        QTest.keyClick(self.station.close_button, Qt.Key.Key_Escape)
        self.assertFalse(self.station.expanded)
        self.assertEqual(self.station.active, 1)
        self.assertTrue(mini.hasFocus())

    def test_scale_changes_card_and_fonts_together_and_clamps_limits(self):
        self.station.move(100, 100)
        mini = self.station.mini
        self.assertEqual(self.station.mini_scale, 1.0)
        labels = (mini.name, mini.value, mini.unit, mini.dots)
        original_pixels = [item.font().pixelSize() for item in labels]
        self.assertTrue(all(pixels > 0 for pixels in original_pixels))
        for requested, expected in ((1.5, 1.5), (0.1, 0.8), (3.0, 2.0), (1.0, 1.0)):
            with self.subTest(requested=requested):
                self.station.set_mini_scale(requested)
                self.qt.processEvents()
                self.assertAlmostEqual(self.station.mini_scale, expected)
                self.assertAlmostEqual(mini.width(), 138 * expected, delta=1)
                self.assertAlmostEqual(mini.height(), 116 * expected, delta=1)
                for item, original in zip(labels, original_pixels):
                    self.assertAlmostEqual(item.font().pixelSize(), original * expected, delta=1)

    def test_resize_grip_projects_drag_without_moving_or_switching(self):
        self.station.cycle(2)
        self.station.move(100, 100)
        for delta in (QPoint(69, 58), QPoint(60, 0), QPoint(-69, -58)):
            with self.subTest(delta=(delta.x(), delta.y())):
                self.station.set_mini_scale(1.0)
                anchor = self.station.pos()
                # A pending body click must not later fire during handle resizing.
                QTest.mouseClick(self.station.mini, LEFT)
                self.assertTrue(self.station.mini.timer.isActive())
                self.drag_resize_grip(delta)
                expected = max(0.8, min(2.0, 1.0 + (delta.x() * 138 + delta.y() * 116) / (138 ** 2 + 116 ** 2)))
                self.assertAlmostEqual(self.station.mini_scale, expected, places=5)
                self.assertEqual(self.station.pos(), anchor)
                self.assertEqual(self.station.active, 2)
                self.assertFalse(self.station.expanded)
                self.assertFalse(self.station.mini.timer.isActive())
                saved = json.loads((quota_app.STATE / "settings.json").read_text(encoding="utf-8"))
                self.assertAlmostEqual(saved["mini_scale"], expected, places=5)
        self.wait_for_click()
        self.assertEqual(self.station.active, 2)

    def test_resize_grip_click_and_double_click_do_not_trigger_body_actions(self):
        self.station.move(100, 100)
        grip = self.station.mini.resize_grip
        anchor = self.station.pos()
        QTest.mouseClick(grip, LEFT)
        QTest.mouseDClick(grip, LEFT)
        QTest.mouseRelease(grip, LEFT)
        self.wait_for_click()
        self.assertEqual(self.station.mini_scale, 1.0)
        self.assertEqual(self.station.pos(), anchor)
        self.assertEqual(self.station.active, 0)
        self.assertFalse(self.station.expanded)
        self.assertFalse(self.station.mini.timer.isActive())

    def test_scale_persists_and_ball_reuses_it_with_hidden_grip(self):
        self.station.move(100, 100)
        self.station.set_mini_scale(1.4, persist=True)
        self.station.set_shape("ball")
        self.qt.processEvents()
        self.assertFalse(self.station.mini.resize_grip.isVisible())
        self.assertAlmostEqual(self.station.mini.width(), 124 * 1.4, delta=1)
        self.assertAlmostEqual(self.station.mini.height(), 124 * 1.4, delta=1)
        restored = quota_app.Station(offline=True)
        try:
            restored.poll.stop()
            restored.clock.stop()
            restored.show()
            self.qt.processEvents()
            self.assertAlmostEqual(restored.mini_scale, 1.4)
            self.assertEqual(restored.shape, "ball")
            self.assertFalse(restored.mini.resize_grip.isVisible())
            restored.set_shape("card")
            self.qt.processEvents()
            self.assertTrue(restored.mini.resize_grip.isVisible())
            self.assertAlmostEqual(restored.mini.width(), 138 * 1.4, delta=1)
            self.assertAlmostEqual(restored.mini.height(), 116 * 1.4, delta=1)
        finally:
            restored.mini.timer.stop()
            restored.poll.stop()
            restored.clock.stop()
            restored.tray.hide()
            restored.close()
            restored.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.qt.processEvents()

    def test_body_click_and_double_click_still_work_after_resize(self):
        self.station.move(100, 100)
        self.station.set_mini_scale(1.5)
        self.qt.processEvents()
        QTest.mouseClick(self.station.mini, LEFT)
        self.wait_for_click()
        self.assertEqual(self.station.active, 1)
        self.double_click(min(80, max(1, self.native_double_interval // 3)))
        self.assertTrue(self.station.expanded)
        self.assertEqual(self.station.active, 1)
        self.station.collapse()
        self.assertAlmostEqual(self.station.mini_scale, 1.5)
        self.assertEqual(self.station.active, 1)

    def test_native_and_magpie_reset_dates_work_in_c_locale(self):
        from providers.magpie_provider import normalize

        previous_locale = locale.setlocale(locale.LC_ALL)
        try:
            # English Windows with Python 3.11 rejects Chinese strftime
            # literals even when Python's UTF-8 mode is enabled.
            locale.setlocale(locale.LC_ALL, 'C')
            source = normalize([{
                'provider': 'codex', 'name': 'Codex', 'kind': 'subscription',
                'user': 'locale@example.test',
                'windows': [{'name': '7 days', 'remaining': 72,
                             'resetsAt': '2026-11-17T08:00:00Z'}],
            }])[0]
            native = snapshot(0, 72)
            native['reset_at'] = source['snapshot']['reset_at']
            self.station.receive(0, native, '')
            self.station.receive_sources([source], '')
            self.station.set_source_visible(source['id'], True)
            self.station.expand()
            for key in (0, source['id']):
                row = self.station.rows[self.station.row_keys.index(key)]
                self.assertRegex(row[3].text(), r'^\d{2}-\d{2} \d{2}:\d{2} 重置$')
                self.assertEqual(self.station.snapshots[key]['balance'], 72)
                self.assertNotIn(key, self.station.errors)
            self.assertRegex(self.station.details_text(source['id']),
                             r'剩余 72% · \d{2}-\d{2} \d{2}:\d{2} 重置')
        finally:
            locale.setlocale(locale.LC_ALL, previous_locale)

    def test_refresh_failure_keeps_last_value_then_accepts_actual_zero(self):
        old = snapshot(0, 72.0)
        self.station.receive(0, quota_app.validate_snapshot(old), "")
        self.station.busy.add(0)
        self.station.render()
        self.assertEqual(self.station.mini.value.text(), "72%")
        self.station.receive(0, None, "临时无法连接")
        self.assertEqual(self.station.snapshots[0], old)
        self.assertEqual(self.station.mini.value.text(), "72%")
        self.assertEqual(self.station.mini.unit.text(), "上次余额")
        self.assertEqual(self.station.rows[0][3].text(), "更新失败")
        self.assertNotIn(0, self.station.busy)
        self.station.receive(0, quota_app.validate_snapshot(snapshot(0, 0.0)), "")
        self.assertEqual(self.station.mini.value.text(), "0%")
        self.assertEqual(self.station.mini.unit.text(), "本周剩余")
        self.assertNotIn(0, self.station.errors)
        self.assertEqual(self.station.rows[0][4].value(), 0)

    def test_initial_failure_is_unavailable_and_credit_zero_is_visible(self):
        self.station.cycle(2)
        self.station.receive(2, None, "未连接")
        self.assertEqual(self.station.mini.value.text(), "—")
        self.assertEqual(self.station.mini.unit.text(), "待连接")
        self.station.receive(2, quota_app.validate_snapshot(snapshot(2, 0.0)), "")
        self.assertEqual(self.station.mini.value.text(), "0")
        self.assertNotIn(2, self.station.errors)
        for invalid in (None, False, float("nan"), -1.0):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                quota_app.validate_snapshot(snapshot(2, invalid))

    def test_update_check_is_silent_and_failed_download_keeps_app_running(self):
        from updater_ui import core
        controller = self.station.updater
        controller.source_mode = False
        release = {'version': '99.0.0', 'newer': True, 'notes': 'Synthetic release'}
        controller.checked(release, '')
        self.assertIsNone(controller.dialog)
        self.assertIn('99.0.0', self.station.update_action.text())
        with patch.object(core, 'prepare_update', side_effect=core.UpdateError('校验失败')), \
             patch.object(self.station, 'quit') as quit_app:
            controller.show()
            self.assertEqual(controller.dialog.action.text(), '一键升级')
            QTest.mouseClick(controller.dialog.action, LEFT)
            self.assertTrue(wait_until(lambda: controller.state == 'error'))
            self.assertIn('校验失败', controller.dialog.status.text())
            quit_app.assert_not_called()
        controller.dialog.close()

    def test_one_click_upgrade_quits_only_after_helper_is_ready(self):
        from updater_ui import core
        from unittest.mock import Mock
        controller = self.station.updater
        controller.checked({'version': '99.0.0', 'newer': True, 'notes': ''}, '')
        helper = Mock(poll=Mock(return_value=None))
        with patch.object(core, 'prepare_update', return_value=Path('synthetic-job.json')), \
             patch.object(core, 'launch_update', return_value=helper) as launch, \
             patch.object(self.station, 'quit') as quit_app:
            controller.show()
            QTest.mouseClick(controller.dialog.action, LEFT)
            self.assertTrue(wait_until(lambda: quit_app.called))
            launch.assert_called_once()
            quit_app.assert_called_once()
        controller.dialog.close()

    def test_cancelled_update_never_starts_installer(self):
        from updater_ui import core
        import threading
        gate = threading.Event()
        controller = self.station.updater
        controller.checked({'version': '99.0.0', 'newer': True, 'notes': ''}, '')
        def prepare(*_args):
            gate.wait(2)
            return Path('synthetic-job.json')
        with patch.object(core, 'prepare_update', side_effect=prepare), \
             patch.object(core, 'launch_update') as launch, patch.object(self.station, 'quit') as quit_app:
            controller.show()
            QTest.mouseClick(controller.dialog.action, LEFT)
            controller.dialog.close()
            gate.set()
            self.assertTrue(wait_until(lambda: controller.state == 'error'))
            launch.assert_not_called()
            quit_app.assert_not_called()

    def magpie_sources(self):
        from providers.magpie_provider import normalize
        return normalize([
            {'provider': 'codex', 'name': 'Codex', 'kind': 'subscription', 'user': account,
             'windows': [{'name': '7 days', 'remaining': amount}]}
            for account, amount in [('one@example.test', 81), ('two@example.test', 24)]
        ])

    def test_selection_changes_card_cycle_and_expanded_rows_and_persists(self):
        sources = self.magpie_sources()
        self.station.receive_sources(sources, '')
        first, second = [source['id'] for source in sources]
        self.assertEqual(self.station.visible_sources, [0, 1, 2])
        self.station.set_source_visible(0, False)
        self.station.set_source_visible(2, False)
        self.station.set_source_visible(second, True)
        self.assertEqual(self.station.row_keys, [1, second])
        self.station.cycle(1)
        self.assertEqual(self.station.active_key, second)
        self.assertEqual(self.station.mini.value.text(), '24%')
        self.station.expand()
        self.assertEqual(len(self.station.rows), 2)
        self.assertEqual(self.station.rows[1][1].text(), '24%')
        saved = json.loads((quota_app.STATE / 'settings.json').read_text('utf-8'))
        self.assertEqual(saved['visible_sources'], [1, second])
        restored = quota_app.Station(offline=True)
        try:
            self.assertEqual(restored.visible_sources, [1, second])
            self.assertIn(first, restored.sources)
            self.assertEqual(restored.snapshots[second]['balance'], 24)
        finally:
            restored.poll.stop()
            restored.clock.stop()
            restored.tray.hide()
            restored.close()
            restored.deleteLater()

    def test_empty_selection_is_usable_and_survives_restart(self):
        for key in [0, 1, 2]:
            self.station.set_source_visible(key, False)
        self.station.cycle(-1)
        self.station.expand()
        self.assertIsNone(self.station.active_key)
        self.assertEqual(self.station.rows, [])
        self.assertEqual(self.station.mini.unit.text(), '选择显示来源')
        self.station.show_sources()
        self.assertFalse(any(box.isChecked() for box in self.station.source_picker.checkboxes.values()))
        self.station.source_picker.checkboxes[1].setChecked(True)
        self.assertEqual(self.station.visible_sources, [1])
        self.assertEqual(self.station.active_key, 1)
        self.station.source_picker.close()

    def test_magpie_refresh_does_not_reselect_or_switch_accounts(self):
        sources = self.magpie_sources()
        first, second = [source['id'] for source in sources]
        self.station.receive_sources(sources, '')
        self.station.set_source_visible(second, True)
        self.station.cycle(3)
        self.station.receive_sources(list(reversed(sources)), '')
        self.assertEqual(self.station.active_key, second)
        self.assertNotIn(first, self.station.visible_sources)
        self.assertEqual(self.station.mini.value.text(), '24%')
        self.station.receive_sources(None, 'Magpie 未连接')
        self.assertEqual(self.station.mini.value.text(), '24%')
        self.assertEqual(self.station.mini.unit.text(), '上次余额')
        self.station.receive_sources([sources[0]], '')
        self.assertIn(second, self.station.visible_sources)
        self.assertFalse(self.station.sources[second]['available'])
        self.assertIn(second, self.station.errors)
        self.station.receive_sources(sources, '')
        self.assertNotIn(second, self.station.errors)
        self.assertEqual(self.station.active_key, second)

    def test_picker_checkbox_applies_immediately_without_network_offline(self):
        sources = self.magpie_sources()
        self.station.receive_sources(sources, '')
        self.station.show_sources()
        picker = self.station.source_picker
        key = sources[0]['id']
        picker.checkboxes[key].setChecked(True)
        picker.checkboxes[0].setChecked(False)
        self.assertEqual(self.station.visible_sources, [1, 2, key])
        self.assertEqual(picker.count.text(), '已选 3 项')
        self.assertFalse(picker.refresh_button.isEnabled())
        self.assertFalse(self.station.magpie_busy)
        picker.close()
        self.station.show_sources()
        self.assertTrue(picker.checkboxes[key].isChecked())
        self.assertFalse(picker.checkboxes[0].isChecked())
        picker.close()

    def test_disabled_native_sources_are_not_polled(self):
        self.station.set_source_visible(0, False)
        self.station.set_source_visible(2, False)
        module = type('Provider', (), {'fetch': staticmethod(lambda: snapshot(1, 12))})()
        class ImmediateThread:
            def __init__(self, target, **kwargs):
                self.target = target
            def start(self):
                self.target()
        self.station.offline = False
        try:
            with patch.object(quota_app.importlib, 'import_module', return_value=module) as load, \
                 patch.object(quota_app.threading, 'Thread', ImmediateThread):
                self.station.refresh_native()
                load.assert_called_once_with('providers.qoder_provider')
        finally:
            self.station.offline = True

    def test_one_click_sync_saves_path_and_keeps_existing_checkbox_choices(self):
        sources = self.magpie_sources()
        self.station.receive_sources(sources, '')
        self.station.set_source_visible(1, False)
        self.station.set_source_visible(sources[1]['id'], True)
        chosen = list(self.station.visible_sources)
        connection = {'executable': 'D:/Apps/Magpie/magpie.exe', 'port': 4567,
                      'version': '1.2.3', 'transport': 'gateway', 'synced_at': time.time(),
                      'source_count': 2, 'readable_count': 2}
        self.station.show_sources()
        picker = self.station.source_picker
        self.assertFalse(picker.connection_details.isVisible())
        class ImmediateThread:
            def __init__(self, target, **kwargs):
                self.target = target
            def start(self):
                self.target()
        self.station.offline = False
        self.station.render()
        try:
            with patch('providers.magpie_provider.synchronize', return_value={'sources': sources, 'connection': connection}) as sync, \
                 patch.object(quota_app.threading, 'Thread', ImmediateThread):
                QTest.mouseClick(picker.refresh_button, LEFT)
                sync.assert_called_once_with({})
            self.assertEqual(self.station.visible_sources, chosen)
            self.assertEqual(picker.status.text(), '已同步 2 个来源')
            self.assertFalse(self.station.magpie_busy)
            saved = json.loads((quota_app.STATE / 'settings.json').read_text('utf-8'))
            self.assertEqual(saved['visible_sources'], chosen)
            self.assertEqual(saved['magpie_connection'], connection)
            QTest.mouseClick(picker.details_button, LEFT)
            self.assertTrue(picker.connection_details.isVisible())
            self.assertIn(connection['executable'], picker.connection_details.text())
            self.assertIn('4567', picker.connection_details.text())
        finally:
            self.station.offline = True
            picker.close()

    def test_sync_failure_preserves_last_quota_and_exposes_detected_path(self):
        sources = self.magpie_sources()
        self.station.receive_sources(sources, '')
        key = sources[0]['id']
        old = dict(self.station.snapshots[key])
        self.station.magpie_syncing = True
        self.station.receive_sources({'connection': {'executable': 'D:/Apps/Magpie/magpie.exe'}}, '同步失败')
        self.assertEqual(self.station.snapshots[key], old)
        self.assertEqual(self.station.magpie_error, '同步失败')
        self.assertEqual(self.station.magpie_sync_message, '')
        self.station.show_sources()
        self.assertIn('D:/Apps/Magpie/magpie.exe', self.station.source_picker.connection_details.text())
        self.assertEqual(self.station.source_picker.status.text(), '同步失败')
        self.station.source_picker.close()

    def test_render_synthetic_card_and_paper_in_memory(self):
        for index, balance in enumerate((72.0, 1280.0, 3560.0)):
            self.station.receive(index, snapshot(index, balance), "")
        for expanded in (False, True):
            if expanded:
                self.station.expand()
            self.qt.processEvents()
            pixmap = QPixmap(self.station.size())
            pixmap.fill(Qt.GlobalColor.transparent)
            QWidget.render(self.station, pixmap)
            self.assertFalse(pixmap.isNull())
            self.assertGreater(pixmap.width(), 100)
            self.assertGreater(pixmap.height(), 100)
            # Export only when explicitly requested; never capture the desktop.
            artifact_dir = os.environ.get("QUOTA_TEST_RENDER_DIR")
            if artifact_dir:
                destination = Path(artifact_dir).resolve()
                if not destination.is_relative_to(quota_app.BASE.resolve()):
                    self.fail("Render directory must stay within this project")
                destination.mkdir(parents=True, exist_ok=True)
                self.assertTrue(pixmap.save(str(destination / ("paper.png" if expanded else "card.png"))))


if __name__ == "__main__":
    unittest.main()
