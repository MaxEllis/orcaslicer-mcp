# Development

```bash
uv venv && uv pip install -e ".[dev]"
uv run pytest   # more than 1,200 tests against a mock API, plus a guarded live smoke test
```

The live smoke test skips itself unless `ORCA_API_URL` and `ORCA_API_TOKEN` point at a running OrcaSlicer MCP build. Protocol notes live in [`docs/`](.).

Every push to `main` and every pull request runs the tests on Linux, macOS and Windows (`.github/workflows/tests.yml`).

`scripts/cut-release.sh X.Y.Z` cuts a release. The tag it pushes starts `.github/workflows/publish-pypi.yml`, which publishes to PyPI with [trusted publishing](https://docs.pypi.org/trusted-publishers/), so no PyPI token is stored anywhere.
