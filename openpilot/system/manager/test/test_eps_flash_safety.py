import os
import tempfile
import unittest
from pathlib import Path

from openpilot.system.manager.eps_flash_safety import eps_stage_succeeded, validate_eps_flash_request


class TestEpsFlashSafety(unittest.TestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.eps_dir = Path(self._tmp.name)
    self.rwd_dir = self.eps_dir / "rwd" / "model"
    self.rwd_dir.mkdir(parents=True)
    self.image = self.rwd_dir / "stock.rwd"
    self.image.write_bytes(b"test")

  def tearDown(self):
    self._tmp.cleanup()

  def validate(self, action, bus="1", image=None, **kwargs):
    return validate_eps_flash_request(
      action, bus, str(image or self.image), offroad=True, brand="honda", eps_dir=str(self.eps_dir),
      guided_files=("model/stock.rwd",), **kwargs,
    )

  def test_diagnostic_needs_only_valid_bus_and_offroad(self):
    self.assertEqual(self.validate("diag", image="/not/a/file"), "/not/a/file")
    with self.assertRaisesRegex(ValueError, "offroad"):
      validate_eps_flash_request("diag", "1", "", offroad=False, brand="honda",
                                 eps_dir=str(self.eps_dir), guided_files=())
    with self.assertRaisesRegex(ValueError, "CAN bus"):
      self.validate("diag", bus="2")

  def test_non_honda_is_rejected(self):
    with self.assertRaisesRegex(ValueError, "Honda and Acura"):
      validate_eps_flash_request("diag", "1", "", offroad=True, brand="toyota",
                                 eps_dir=str(self.eps_dir), guided_files=())

  def test_dry_run_accepts_only_reviewed_image(self):
    self.assertEqual(self.validate("dry_run"), os.path.realpath(self.image))
    outside = self.eps_dir / "outside.rwd"
    outside.write_bytes(b"test")
    with self.assertRaisesRegex(ValueError, "allowlist"):
      self.validate("dry_run", image=outside)

  def test_flash_requires_matching_successful_dry_run(self):
    with self.assertRaisesRegex(ValueError, "successful dry run"):
      self.validate("flash")
    with self.assertRaisesRegex(ValueError, "successful dry run"):
      self.validate("flash", approved_image=os.path.realpath(self.image), approved_bus="0")
    self.assertEqual(
      self.validate("flash", approved_image=os.path.realpath(self.image), approved_bus="1"),
      os.path.realpath(self.image),
    )

  def test_dry_run_success_requires_safe_abort_marker(self):
    marker = "Safe mode: aborting before mutating actions"
    self.assertFalse(eps_stage_succeeded("dry_run", 0, "traceback", marker))
    self.assertTrue(eps_stage_succeeded("dry_run", 0, marker, marker))
    self.assertFalse(eps_stage_succeeded("dry_run", 1, marker, marker))
    self.assertTrue(eps_stage_succeeded("flash", 0, "", marker))


if __name__ == "__main__":
  unittest.main()
