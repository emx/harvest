# Review + Test Report: Add HARVEST_ARIA2C_PATH env var for bundled aria2c support

## Verdict
PASS

## Code Review Findings

| Finding | Severity | Location | Description |
|---------|----------|----------|-------------|
| CR-01 | Low | downloader.py:118 | `except FileNotFoundError` won't catch `PermissionError` if `HARVEST_ARIA2C_PATH` points to a non-executable file. `is_file()` check passes but `Popen` raises `PermissionError` (subclass of `OSError`, not `FileNotFoundError`). Broadening to `except OSError` would handle this edge case. |

## Production Code Assessment

Clean implementation:
- `get_aria2c_path()` (lines 40-52): env var override with file-existence validation, clean fallback to `shutil.which`
- `check_aria2_available()` (line 59): correctly delegates to new helper, caching preserved
- `Aria2RpcManager.start()` (lines 94-100): resolved path used in cmd, None check returns False before Popen
- Non-breaking change: absent env var = identical behavior to before

## Test Coverage

3 new tests in `TestGetAria2cPath`:
- Env var set + file exists → returns path
- Env var set + file missing → returns None
- No env var → falls back to `shutil.which`

`TestCheckAria2Available` updated to mock `get_aria2c_path` instead of `shutil.which` — correct layering.

76/76 tests passing. Zero ruff issues.

## Test Coverage Gaps

| Gap | Risk | Description |
|-----|------|-------------|
| TG-01 | Low | No test for non-executable HARVEST_ARIA2C_PATH (relates to CR-01) |

## Tests Written

Shadow mode — no gap tests written. Advisory only.

## Summary

Trivial, well-scoped feature. One Low-severity edge case (PermissionError on non-executable path) noted — not blocking.
