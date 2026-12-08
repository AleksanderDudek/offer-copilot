# 007 — API access, uploads and data lifecycle: tasks

- [x] **T1** — services package + routes split, domain errors and one handler (no behaviour change) · AC11
- [x] **T2** — auth: `Authenticator`, API keys, local mode, principal in audit · AC1, AC2
- [x] **T3** — rate limiting (memory + Redis) · AC3
- [x] **T4** — `POST /uploads` + file runs · AC4, AC5
- [x] **T5** — `DELETE /runs/{id}` + retention loop + `POST /admin/retention` · AC6, AC7
- [x] **T6** — profile documents, `DELETE /profile`, re-index job + progress · AC8, AC9, AC10
- [x] **T7** — compose (uploads volume, profile rw, Redis), `.env.example`, docs, CHANGELOG, spec table, plan

## Verification
```bash
uv run pytest -q tests/unit/test_api_auth.py tests/unit/test_profile_service.py tests/integration/test_api_access.py \
  tests/integration/test_api_uploads.py tests/integration/test_api_profile.py tests/integration/test_api_e2e.py
```
