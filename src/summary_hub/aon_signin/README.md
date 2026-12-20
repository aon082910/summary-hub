# aon_signin (vendored)

Copy of the Python module from the private repo `aon082910/aon-signin`, tag **`v1.0.2`** (commit `e1d5e4d`), AoN Sign-In Spec 1.0.2.

- `*.py` are byte-identical to `python/aon_signin/` at that tag.
- `testdata/cases.json` is `conformance/cases.json` from the same tag. Always copy the module and `cases.json` together: the tests fail on a mismatched pair.
- Do not edit these files here. Fix the module in `aon-signin`, tag it, and copy both again.
- The module's own tests (`test_conformance.py`, `test_unit.py`) run with the app's tests: `pytest` lists this folder in `testpaths` (`pyproject.toml`).
- Runtime dependencies: `argon2-cffi` and `bcrypt` (both in `pyproject.toml`).
- Summary-Hub's own sign-in code is `../auth.py`. Its old scrypt hashes (hex salt and key in `auth.json`) are turned into the module's `$scrypt$ln=14,r=8,p=1$...` form there, not here.
