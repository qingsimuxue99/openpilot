import os
import tempfile
import unittest
from unittest import mock

from openpilot.common.eps_flash_state import (
  read_status,
  reset_control_state,
  submit_request,
  take_request,
  update_status,
)


class TestEpsFlashState(unittest.TestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self._env = mock.patch.dict(os.environ, {"EPS_FLASH_STATE_DIR": self._tmp.name})
    self._env.start()

  def tearDown(self):
    self._env.stop()
    self._tmp.cleanup()

  def test_request_is_consumed_once(self):
    reset_control_state()
    request_id = submit_request("diag", "/tmp/image.rwd", "1")
    request = take_request()
    self.assertEqual(request["request_id"], request_id)
    self.assertEqual(request["action"], "diag")
    self.assertIsNone(take_request())

  def test_invalid_request_is_discarded(self):
    reset_control_state()
    submit_request("invalid", "", "1")
    self.assertIsNone(take_request())
    self.assertIsNone(take_request())

  def test_status_merge_and_reset(self):
    reset_control_state()
    update_status(running=True, action="dry_run", result="partial")
    status = read_status()
    self.assertTrue(status["running"])
    self.assertEqual(status["action"], "dry_run")
    reset_control_state()
    status = read_status()
    self.assertFalse(status["running"])
    self.assertEqual(status["result"], "")


if __name__ == "__main__":
  unittest.main()
