# Review: bugs & improvements in dyndns-docker-client

## Context
User asked for a review of the project for bugs and things to improve. I read `update_dyndns.py`, `notify.py`, `Dockerfile`, CI, and ran the suite (125 passed, but it takes **136 s**, which suggests real network calls/sleeps in tests). Below are the verified findings, then the proposed fixes in priority order.

## Part 1 — Real bugs (recommend fixing all)

1. **Crash on config reload when file is empty/temporarily missing** — `update_dyndns.py:1384-1394`
   - Editors often truncate-then-write or rename-on-save. `os.path.getmtime()` raises `FileNotFoundError`, and `yaml.safe_load` of an empty file returns `None` → `validate_config(None)` does `"timer" not in None` → `TypeError` → main loop dies, container exits.
   - Fix: wrap `getmtime` in try/except (skip tick), and in `validate_config` return False if `config` isn't a dict. Only update `last_config_mtime` after a successful load so a fixed file is picked up.

2. **Cloudflare failed PATCH is reported as "nochg"** — `update_cloudflare`, lines 521-525 / 547-551
   - If PATCH returns non-2xx, `updated` stays False and `nochg` stays True → returns `"nochg"` → failure silently swallowed, no error notification, no retry.
   - Fix: on `not resp_patch.ok` log ERROR and set `nochg = False` (→ returns False).

3. **No timeouts on Cloudflare / ipv64 HTTP calls** — `get_cloudflare_zone_id`, `get_cloudflare_record_id`, `update_cloudflare` GET/PATCH, `update_ipv64`
   - A hung connection blocks the single-threaded main loop forever.
   - Fix: add `timeout=10` everywhere (dyndns2 + IP services already have it). Also handle non-JSON Cloudflare responses gracefully.

4. **API tokens leak into logs and notifications**
   - ipv64 (`key=` query param) and dyndns2 (`token=` param) — on a connection error, requests' exception text contains the full URL incl. query string (`...Max retries exceeded with url: /nic/update?domain=x&key=SECRET`). That string is logged at ERROR and sent via `send_error_notification` to Discord/ntfy/email etc.
   - Fix: a small `_redact(text, secrets)` helper applied to exception messages in `update_ipv64`, `update_dyndns2`, and `BaseProvider.update_unified` (redact `token`, `api_token`, `password`). Same for telegram `bot_token` in `notify.py` error messages.

5. **notify.py logs go to a second copy of the module** — `notify.py` (`from update_dyndns import log` in every function)
   - The app runs as `python update_dyndns.py`, i.e. module `__main__`. `import update_dyndns` therefore loads a **second copy** (prints "DYNDNS CLIENT STARTUP" again) with its own fresh `state`: console level always INFO, no file logger. Result: `consolelevel`/`loglevel`/file logging are ignored for all notification logs.
   - Fix: let notify use an injectable logger — `notify.set_logger(log)` called from `update_dyndns.main()`, default fallback = simple print. Remove all the repeated `try: from update_dyndns import log` blocks (≈20 of them). Also removes the circular import.

6. **`get_interface_ipv6` ignores the interface name** — line 945
   - Only checks the interface exists, then returns the first non-`fe80` IPv6 of `gethostname()` — can be a ULA (`fd..`), docker address, or wrong NIC. Same weakness in IPv4 fallback branch (`getaddrinfo(gethostname())`).
   - Fix: read `/proc/net/if_inet6`, filter by interface name and global scope (scope `00`), skip ULA/deprecated; use `ipaddress.ip_address(...).is_global`.

7. **IPv6 fallback service list contains dual-stack/IPv4 endpoints** — `IPResolver._get_services`
   - `ifconfig.me/ip` and `icanhazip.com` usually answer with IPv4 → noisy WARNINGs every cycle before a real v6 service is tried. Replace with v6-only endpoints (`https://api6.ipify.org`, `https://ipv6.icanhazip.com`, `https://v6.ident.me`).

## Part 2 — Improvements (cleanup, lower risk)

8. **Remove dead/duplicate code in `update_dyndns.py`**
   - Legacy branch in `update_provider` (lines ~799-886) is unreachable in practice (`validate_config` already guarantees `create_provider` succeeds) and duplicates notification logic. Replace with: create provider → `update_unified` → map result. Outer `except` should `return False` (currently returns `None`).
   - Unused: `initialize_logging` (also calls `setup_logging` with wrong args), `should_log`, unused imports (`subprocess`, `re`, `array`, `tempfile`, duplicate `abc` import). The mirrored globals (`config`, `log_level`, `console_level`, `file_logger_instance`) + `state` can be collapsed to `state` only (check tests for references before removing).
   - Use `ipaddress` for `validate_ipv4`/`validate_ipv6` (already imported, unused).

9. **Last-IP cache lives in `/tmp`** — lost on container recreate, so `skip_update_on_startup` doesn't really work across `docker compose up` after image pull. Make the path configurable (`state_dir`, default `/app/config/.state` or keep `/tmp` as fallback if not writable).

10. **Notification cooldown is per service, not per event level** — an ERROR notification suppresses the following UPDATE ("recovered") notification for the cooldown period. Key cooldown file by `service + level`.

11. **Docker image**
    - `pip install requests pyyaml` ignores `requirements.txt` → use `COPY requirements.txt` + `pip install -r`.
    - Runs as root → add non-root user.
    - Add `.dockerignore` (tests, docs, .git).
    - Optionally bump base to `python:3.12-slim`.

12. **CI** — `.github/workflows/tests.yml` uses `actions/checkout@v2`/`setup-python@v2` (deprecated, Node 12) and Python 3.9 while the image uses 3.11. Bump to v4/v5 and test on the image's Python version; drop the "debug environment" step.

13. **Slow tests (136 s)** — find tests doing real network calls/sleeps (`pytest --durations=15`) and mock `requests`/`time.sleep`.

## Implementation order
1. Part 1 items 1-4 (small, local edits in `update_dyndns.py`), add a unit test for each (empty config reload, Cloudflare PATCH 500 → False, token redaction).
2. Item 5 (notify logger injection) + item 7.
3. Item 6 (interface IPv6 via `/proc/net/if_inet6`) with a test that mocks the file content.
4. Part 2 as separate commits on a branch (not main), each with the test suite green.

## Verification
- `python -m pytest tests/ -q` after each step.
- New tests: reload with empty/missing config doesn't raise; Cloudflare PATCH failure returns False and triggers error notification; exception message with `key=SECRET` is redacted in both log and notification; `get_interface_ipv6` picks the correct address from a mocked `/proc/net/if_inet6`.
- `docker build -t dyndns-test .` and run with `config/config.example.yaml`-based config to confirm startup prints "DYNDNS CLIENT STARTUP" only once and DEBUG notify logs respect `consolelevel`.
