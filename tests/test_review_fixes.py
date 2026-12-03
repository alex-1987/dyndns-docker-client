#!/usr/bin/env python3
"""
Tests for the fixes from docs/CODE_REVIEW_FINDINGS.md, items 1-4:
1. Config reload with empty/broken/missing file
2. Cloudflare PATCH failure is reported as failure
3. Timeouts on Cloudflare / ipv64 HTTP calls
4. Secrets are redacted from logs and notifications
"""

from unittest.mock import patch, MagicMock

import requests

import update_dyndns
import notify


def _response(json_data=None, ok=True, status=200, text=""):
    resp = MagicMock()
    resp.ok = ok
    resp.status_code = status
    resp.text = text
    if json_data is None:
        resp.json.side_effect = ValueError("no json")
    else:
        resp.json.return_value = json_data
    return resp


CF_PROVIDER = {
    "name": "cf",
    "type": "cloudflare",
    "api_token": "CF_SECRET_TOKEN",
    "zone": "example.com",
    "record_name": "home.example.com",
}


# --- 1. Config reload -------------------------------------------------------

class TestConfigReload:
    @patch('update_dyndns.log')
    def test_validate_config_rejects_none(self, mock_log):
        assert update_dyndns.validate_config(None) is False

    @patch('update_dyndns.log')
    def test_validate_config_rejects_non_mapping(self, mock_log):
        assert update_dyndns.validate_config(["a", "b"]) is False

    @patch('update_dyndns.log')
    def test_load_empty_file_returns_none(self, mock_log, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text("")
        assert update_dyndns.load_config_file(str(cfg)) is None

    @patch('update_dyndns.log')
    def test_load_missing_file_returns_none(self, mock_log, tmp_path):
        assert update_dyndns.load_config_file(str(tmp_path / "missing.yaml")) is None

    @patch('update_dyndns.log')
    def test_load_invalid_yaml_returns_none(self, mock_log, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text("timer: [unclosed\n")
        assert update_dyndns.load_config_file(str(cfg)) is None


# --- 2. Cloudflare PATCH failure -------------------------------------------

class TestCloudflarePatchFailure:
    @patch('update_dyndns.log')
    @patch('update_dyndns.requests.patch')
    @patch('update_dyndns.requests.get')
    def test_patch_500_returns_false(self, mock_get, mock_patch, mock_log):
        mock_get.side_effect = [
            _response({"success": True, "result": [{"id": "zone1"}]}),
            _response({"success": True, "result": [{"id": "rec1", "content": "1.1.1.1"}]}),
        ]
        mock_patch.return_value = _response({"success": False}, ok=False, status=500, text="error")

        assert update_dyndns.update_cloudflare(CF_PROVIDER, "2.2.2.2") is False

    @patch('update_dyndns.log')
    @patch('update_dyndns.requests.patch')
    @patch('update_dyndns.requests.get')
    def test_a_ok_but_aaaa_fails_returns_false(self, mock_get, mock_patch, mock_log):
        mock_get.side_effect = [
            _response({"success": True, "result": [{"id": "zone1"}]}),
            _response({"success": True, "result": [{"id": "recA", "content": "1.1.1.1"}]}),
            _response({"success": True, "result": [{"id": "recAAAA", "content": "2001:db8::1"}]}),
        ]
        mock_patch.side_effect = [
            _response({"success": True}, ok=True),
            _response({"success": False}, ok=False, status=500, text="error"),
        ]

        assert update_dyndns.update_cloudflare(CF_PROVIDER, "2.2.2.2", "2001:db8::2") is False

    @patch('update_dyndns.log')
    @patch('update_dyndns.requests.patch')
    @patch('update_dyndns.requests.get')
    def test_patch_ok_returns_updated(self, mock_get, mock_patch, mock_log):
        mock_get.side_effect = [
            _response({"success": True, "result": [{"id": "zone1"}]}),
            _response({"success": True, "result": [{"id": "rec1", "content": "1.1.1.1"}]}),
        ]
        mock_patch.return_value = _response({"success": True}, ok=True)

        assert update_dyndns.update_cloudflare(CF_PROVIDER, "2.2.2.2") == "updated"

    @patch('update_dyndns.log')
    @patch('update_dyndns.send_notifications')
    @patch('update_dyndns.update_cloudflare', return_value=False)
    def test_false_result_sends_error_notification(self, mock_cf, mock_send, mock_log):
        provider = dict(CF_PROVIDER, notify={"discord": {"enabled": True}})
        result = update_dyndns.update_provider(provider, "2.2.2.2")

        assert result is False
        levels = [c.args[1] for c in mock_send.call_args_list]
        assert "ERROR" in levels

    @patch('update_dyndns.log')
    @patch('update_dyndns.requests.get')
    def test_non_json_response_raises_readable_error(self, mock_get, mock_log):
        mock_get.return_value = _response(None, ok=False, status=502, text="<html>Bad Gateway</html>")
        try:
            update_dyndns.get_cloudflare_zone_id("tok", "example.com")
            assert False, "expected exception"
        except Exception as e:
            assert "HTTP 502" in str(e)


# --- 3. Timeouts -------------------------------------------------------------

class TestTimeouts:
    @patch('update_dyndns.log')
    @patch('update_dyndns.requests.patch')
    @patch('update_dyndns.requests.get')
    def test_cloudflare_calls_use_timeout(self, mock_get, mock_patch, mock_log):
        mock_get.side_effect = [
            _response({"success": True, "result": [{"id": "zone1"}]}),
            _response({"success": True, "result": [{"id": "rec1", "content": "1.1.1.1"}]}),
        ]
        mock_patch.return_value = _response({"success": True}, ok=True)

        update_dyndns.update_cloudflare(CF_PROVIDER, "2.2.2.2")

        for call in mock_get.call_args_list + mock_patch.call_args_list:
            assert call.kwargs.get("timeout") == update_dyndns.HTTP_TIMEOUT

    @patch('update_dyndns.log')
    @patch('update_dyndns.requests.get')
    def test_ipv64_uses_timeout(self, mock_get, mock_log):
        mock_get.return_value = _response({}, text="good")
        update_dyndns.update_ipv64({"token": "t", "domain": "x.ipv64.net"}, "1.2.3.4")
        assert mock_get.call_args.kwargs.get("timeout") == update_dyndns.HTTP_TIMEOUT


# --- 4. Secret redaction ----------------------------------------------------

class TestRedaction:
    def test_redact_replaces_all_secrets(self):
        text = "url /nic/update?domain=x&key=SECRET1 and SECRET2"
        assert update_dyndns._redact(text, ["SECRET1", "SECRET2", None, ""]) == \
            "url /nic/update?domain=x&key=*** and ***"

    @patch('update_dyndns.log')
    @patch('update_dyndns.send_notifications')
    @patch('update_dyndns.requests.get')
    def test_ipv64_connection_error_is_redacted(self, mock_get, mock_send, mock_log):
        mock_get.side_effect = requests.exceptions.ConnectionError(
            "Max retries exceeded with url: /nic/update?domain=x.ipv64.net&key=IPV64_SECRET"
        )
        provider = {
            "name": "ipv64",
            "type": "ipv64",
            "token": "IPV64_SECRET",
            "domain": "x.ipv64.net",
            "notify": {"discord": {"enabled": True}},
        }

        assert update_dyndns.update_provider(provider, "1.2.3.4") is False

        logged = " ".join(str(c) for c in mock_log.call_args_list)
        notified = " ".join(str(c) for c in mock_send.call_args_list)
        assert "IPV64_SECRET" not in logged
        assert "IPV64_SECRET" not in notified
        assert "***" in notified

    @patch('update_dyndns.log')
    @patch('update_dyndns.requests.get')
    def test_dyndns2_connection_error_is_redacted(self, mock_get, mock_log):
        mock_get.side_effect = requests.exceptions.ConnectionError(
            "Max retries exceeded with url: /nic/update?hostname=h&token=DYN_SECRET"
        )
        provider = {
            "name": "dyn",
            "type": "dyndns2",
            "url": "https://dyn.example/nic/update",
            "hostname": "h",
            "token": "DYN_SECRET",
        }

        update_dyndns.update_dyndns2(provider, "1.2.3.4")

        logged = " ".join(str(c) for c in mock_log.call_args_list)
        assert "DYN_SECRET" not in logged

    @patch('notify.logging.getLogger')
    @patch('notify.requests.post')
    def test_telegram_bot_token_is_redacted(self, mock_post, mock_get_logger):
        mock_post.side_effect = requests.exceptions.ConnectionError(
            "Max retries exceeded with url: /botTG_SECRET/sendMessage"
        )
        warning = mock_get_logger.return_value.warning

        assert notify.notify_telegram("TG_SECRET", "123", "msg") is False
        assert "TG_SECRET" not in str(warning.call_args)
