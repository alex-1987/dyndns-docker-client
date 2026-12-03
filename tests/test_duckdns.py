#!/usr/bin/env python3
"""
Tests for DuckDNS support and the more detailed dyndns2 failure logging.
DuckDNS does not speak dyndns2: it expects 'domains'/'token'/'ip'/'ipv6'
and answers OK/KO (plus UPDATED/NOCHANGE with verbose=true).
"""

import sys
from unittest.mock import patch, MagicMock

import pytest

import update_dyndns


def _response(text, status=200):
    resp = MagicMock()
    resp.status_code = status
    resp.text = text
    return resp


DUCK = {
    "name": "duckdns",
    "protocol": "dyndns2",
    "url": "https://www.duckdns.org/update",
    "token": "DUCK_SECRET",
    "domain": "myhost.duckdns.org",
}


@patch("update_dyndns.log")
@patch("update_dyndns.requests.get")
class TestDuckDNS:
    def test_sends_duckdns_params(self, mock_get, mock_log):
        mock_get.return_value = _response("OK\n1.2.3.4\n\nUPDATED")
        update_dyndns.update_dyndns2(DUCK, "1.2.3.4", "2001:db8::1")
        params = mock_get.call_args.kwargs["params"]
        assert params == {
            "domains": "myhost",
            "token": "DUCK_SECRET",
            "verbose": "true",
            "ip": "1.2.3.4",
            "ipv6": "2001:db8::1",
        }
        assert mock_get.call_args.kwargs["timeout"] == update_dyndns.HTTP_TIMEOUT

    def test_multiple_domains_are_stripped(self, mock_get, mock_log):
        mock_get.return_value = _response("OK\n1.2.3.4\n\nUPDATED")
        provider = dict(DUCK, domain="a.duckdns.org, b")
        update_dyndns.update_dyndns2(provider, "1.2.3.4")
        assert mock_get.call_args.kwargs["params"]["domains"] == "a,b"

    @pytest.mark.parametrize("text, expected", [
        ("OK\n1.2.3.4\n\nUPDATED", "updated"),
        ("OK\n1.2.3.4\n\nNOCHANGE", "nochg"),
        ("OK", "updated"),
        ("KO", None),
        ("", None),
    ])
    def test_response_mapping(self, mock_get, mock_log, text, expected):
        mock_get.return_value = _response(text)
        assert update_dyndns.update_dyndns2(DUCK, "1.2.3.4") == expected

    def test_ko_logs_reason_without_token(self, mock_get, mock_log):
        mock_get.return_value = _response("KO")
        update_dyndns.update_dyndns2(DUCK, "1.2.3.4")
        errors = [c.args[0] for c in mock_log.call_args_list if c.args[1] == "ERROR"]
        assert len(errors) == 1
        assert "KO" in errors[0] and "myhost" in errors[0]
        assert "DUCK_SECRET" not in errors[0]

    def test_connection_error_is_redacted(self, mock_get, mock_log):
        mock_get.side_effect = Exception("https://www.duckdns.org/update?token=DUCK_SECRET")
        assert update_dyndns.update_dyndns2(DUCK, "1.2.3.4") is None
        logged = " ".join(c.args[0] for c in mock_log.call_args_list)
        assert "DUCK_SECRET" not in logged


@patch("update_dyndns.log")
@patch("update_dyndns.requests.get")
def test_dyndns2_failure_log_has_status_and_hint(mock_get, mock_log):
    mock_get.return_value = _response("badauth", status=401)
    provider = {"name": "noip", "protocol": "dyndns2", "url": "https://x/nic/update",
                "username": "u", "password": "PW_SECRET", "hostname": "h.example"}
    assert update_dyndns.update_dyndns2(provider, "1.2.3.4") is None
    error = next(c.args[0] for c in mock_log.call_args_list if c.args[1] == "ERROR")
    assert "HTTP 401" in error and "h.example" in error and "rejected" in error
    assert "PW_SECRET" not in error


def test_script_mode_does_not_import_module_twice():
    """notify.py's 'from update_dyndns import log' must reuse the running script,
    not load update_dyndns.py a second time (second state, second STARTUP print)."""
    import subprocess
    import textwrap
    code = textwrap.dedent(f"""
        import sys, types
        path = {update_dyndns.__file__!r}
        src = open(path).read().replace('if __name__ == "__main__":\\n    main()', '')
        mod = types.ModuleType("__main__")
        mod.__file__ = path
        sys.modules["__main__"] = mod
        exec(compile(src, path, "exec"), mod.__dict__)
        import update_dyndns
        assert update_dyndns is mod, "module was imported twice"
    """)
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            cwd=update_dyndns.__file__.rsplit("/", 1)[0])
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("DYNDNS CLIENT STARTUP") == 1
