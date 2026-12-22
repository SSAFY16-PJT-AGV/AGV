"""Verify the physical server cannot activate simulation by stale environment."""
import os
import unittest
from unittest.mock import Mock, patch

from server import main


class FieldLifespanTests(unittest.IsolatedAsyncioTestCase):
    async def test_stale_virtual_settings_rejected_before_connect(self):
        for name in ('AGV_SIM_CONFIG', 'AGV_FIELD_DRILL', 'AGV_LIVE_DEMO'):
            with self.subTest(name=name), patch.dict(os.environ, {name: '1'}, clear=True), \
                    patch.object(main, 'start_mqtt') as start:
                with self.assertRaisesRegex(RuntimeError, '실물'):
                    async with main.lifespan(main.app):
                        self.fail('unexpected startup')
                start.assert_not_called()
        self.assertFalse(any(p.startswith('/simulation') for p in main.app.openapi()['paths']))

    async def test_live_runtime_and_mqtt_close_after_failure(self):
        runtime = Mock()
        with patch.dict(os.environ, {}, clear=True), patch.dict(main.app.state._state, {}), \
                patch.object(main, 'start_mqtt') as start, patch.object(main, 'stop_mqtt') as stop, \
                patch.object(main, 'load_live_runtime', return_value=runtime):
            with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                async with main.lifespan(main.app):
                    self.assertIs(main.app.state.live_runtime, runtime)
                    raise RuntimeError('interrupted')
            runtime.start.assert_called_once()
            runtime.stop.assert_called_once()
            stop.assert_called_once_with(start.return_value)
            self.assertIsNone(main.app.state.live_runtime)
