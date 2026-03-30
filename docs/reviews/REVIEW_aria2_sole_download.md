# Review + Test Report: Make aria2 the sole download method

## Verdict
FAIL

## Code Review Findings

| Finding | Severity | Location | Description |
|---------|----------|----------|-------------|
| CR-01 | High | tests/test_main.py:59 | `run_cycle()` tests omit required `aria2` param — would TypeError. Masked by SOCKS proxy ERRORs in this environment. All 5 `TestRunCycleProcessesCollects`/`TestRunCycleIdempotent`/`TestRunCycleNoResults` tests are broken. |
| CR-02 | Medium | downloader.py:295 | `download_collect` still has `aria2: Aria2RpcManager | None = None` — handoff required making this non-optional. Leaves dead optionality; passing None would crash at `_do_download`. |
| CR-03 | Medium | tests/test_main.py:18-31 | `_clean_env` fixture doesn't clear proxy env vars (`ALL_PROXY`, `HTTPS_PROXY`, etc.) unlike test_downloader.py's fixture, causing `run_assets_only` tests to fail in proxy environments. |

## Production Code Assessment

The production code refactor in `main.py` and `downloader.py` is well-executed:
- `--use-aria2` flag removed, `aria2` made unconditional in `run()` with fail-hard startup
- `_download_file` (httpx streaming path) and `_STREAM_TIMEOUT` fully removed
- `_do_download` correctly simplified to aria2-only
- STAC re-fetch on aria2 failure correctly preserved in `download_collect` (lines 358-373)
- `tqdm` dependency already absent from pyproject.toml (was never listed)
- No remnants of `_download_file`, `_STREAM_TIMEOUT`, or `--use-aria2` in source
- `run_cycle` signature correctly made `aria2` non-optional

One spec deviation: `download_collect` signature (CR-02) should match `run_cycle` and `_do_download` in making `aria2` required.

## Test Coverage Gaps

| Gap | Risk | Description |
|-----|------|-------------|
| TG-01 | High | `run_cycle` integration with aria2 param untested (all callers broken) |
| TG-02 | Medium | No test for `run()` fail-hard when `check_aria2_available()` returns False |
| TG-03 | Medium | No test for `run()` fail-hard when `aria2.start()` returns False |
| TG-04 | Low | Incomplete download resume (control file exists) path not tested |

## Tests Written

Shadow mode — no gap tests written. Advisory only.

## Summary

Production code is solid. The aria2 refactor achieves the goal cleanly. The blocker is CR-01: all `run_cycle` tests in `test_main.py` are broken because they don't pass the now-required `aria2` parameter. CC must fix the test calls and make `download_collect`'s `aria2` parameter non-optional to match the spec.
