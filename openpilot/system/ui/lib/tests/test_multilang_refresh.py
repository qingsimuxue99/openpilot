from unittest import mock

from openpilot.common.test import OpenpilotTestCase
from openpilot.system.ui.lib import multilang as multilang_module


class FakeParams:
  def __init__(self, language="en"):
    self.language = language
    self.writes = []

  def get(self, key):
    assert key == "LanguageSetting"
    return self.language

  def put(self, key, value, block=False):
    assert key == "LanguageSetting"
    assert block
    self.language = value
    self.writes.append(value)


class TestMultilangRefresh(OpenpilotTestCase):
  def _make_multilang(self, language="en"):
    params = FakeParams(language)
    with mock.patch.object(multilang_module, "Params", lambda: params):
      return multilang_module.Multilang(), params

  def test_change_language_requests_reload(self):
    multilang, params = self._make_multilang()

    assert multilang.change_language("zh-CHS")
    assert params.writes == ["zh-CHS"]
    assert multilang.language == "zh-CHS"
    assert multilang.consume_reload_request()
    assert not multilang.consume_reload_request()

  def test_sync_external_language_change_requests_reload(self):
    multilang, params = self._make_multilang()
    params.language = "zh-CHS"

    assert multilang.sync_language()
    assert multilang.language == "zh-CHS"
    assert multilang.consume_reload_request()
    assert not multilang.sync_language()

  def test_unsupported_language_is_ignored(self):
    multilang, params = self._make_multilang()

    assert not multilang.change_language("invalid")
    assert params.writes == []
    assert multilang.language == "en"
    assert not multilang.consume_reload_request()
