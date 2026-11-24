# One-Time Member Access Codes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace Talk-password workbench login with four per-member, single-use access codes issued alongside the quick-tunnel URL.

**Architecture:** A focused `spark_web.access_codes` module owns code hashing, batch revocation, atomic consumption, and the local distribution file. The existing HTTP handler maps a consumed code to the existing committee user/role model; the tunnel launcher orchestrates URL persistence and batch issuing.

**Tech Stack:** Python 3.13 standard library, SQLite, existing `http.server`, existing vanilla JavaScript, Cloudflare `cloudflared.exe`.

## Global Constraints

- Exactly four codes per batch, bound to `legacy.COMMITTEE_MEMBERS`.
- Codes contain 80 random bits, expire after 30 minutes by default, and work once only.
- Store HMAC-SHA256 hashes, never plaintext codes, in SQLite.
- Do not call Talk authentication during workbench login; Talk publishing remains unchanged.
- Keep current transport, throttling, session, CSRF, and role controls.
- Plaintext distribution is local-only in `current_access.txt`, with current-user-only ACL and Git exclusion.
- Do not create or modify Cloudflare account, DNS, certificate, or named-tunnel resources.

---

### Task 1: Access-code domain module and storage

**Files:**
- Create: `spark_web/access_codes.py`
- Modify: `spark_web/storage.py`
- Modify: `.gitignore`
- Test: `tests/test_access_codes.py`

**Interfaces:**
- Consumes: `Store.transaction()`, `Store.query()`, `legacy.COMMITTEE_MEMBERS`, `config.SESSION_SECRET`.
- Produces: `issue_batch(url: str, *, store: Store, secret: str, root: Path, ttl_minutes: int = 30) -> dict`; `consume(code: str, *, store: Store, secret: str) -> str | None`; `normalize_code(code: str) -> str`.

- [ ] **Step 1: Write failing domain tests**

Create `tests/test_access_codes.py` with tests that call:

```python
issued = access_codes.issue_batch(
    "https://review.trycloudflare.com", store=store,
    secret="fixture-secret", root=Path(tmp), ttl_minutes=30,
)
self.assertEqual(set(issued["codes"]), legacy.COMMITTEE_MEMBERS)
self.assertEqual(len(set(issued["codes"].values())), 4)
rows = store.query("SELECT * FROM access_codes")
self.assertNotIn(issued["codes"]["hanssen"], repr(rows))
member = issued["codes"]["hanssen"]
self.assertEqual(access_codes.consume(member.lower(), store=store, secret="fixture-secret"), "hanssen")
self.assertIsNone(access_codes.consume(member, store=store, secret="fixture-secret"))
```

Add cases for expiry (`ttl_minutes=0`), replacement batch revocation, wrong secret, non-HTTPS URL, and two threads consuming one code where exactly one result is non-null.

- [ ] **Step 2: Run tests to verify they fail**

Run: `py -3.13 -m unittest tests.test_access_codes -v`
Expected: FAIL because `spark_web.access_codes` does not exist.

- [ ] **Step 3: Add schema and minimal domain implementation**

Add to `SCHEMA` in `spark_web/storage.py`:

```sql
CREATE TABLE IF NOT EXISTS access_codes (
  code_hash TEXT PRIMARY KEY,
  username TEXT NOT NULL,
  batch_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_at TEXT,
  revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_access_codes_batch ON access_codes(batch_id);
```

Implement `access_codes.py` using `secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789")` for 16 characters, `hmac.new(secret.encode(), normalized.encode(), hashlib.sha256).hexdigest()` for lookup, and UTC ISO timestamps. `issue_batch` must validate `url.startswith("https://")`, revoke all unused rows, insert four rows in one transaction, then write the URL, member labels, codes, and expiry to `current_access.txt`. Apply `chmod(0o600)` on non-Windows and `icacls <file> /inheritance:r /grant:r <current-user>:F` on Windows; delete the file if protection fails.

`consume` must use one `BEGIN IMMEDIATE` store transaction, select by hash, reject missing/expired/used/revoked rows, then set `used_at` before returning `username`.

Add `current_access.txt` to `.gitignore`.

- [ ] **Step 4: Run domain tests to verify they pass**

Run: `py -3.13 -m unittest tests.test_access_codes -v`
Expected: all tests PASS.

- [ ] **Step 5: Commit**

```bash
git add spark_web/access_codes.py spark_web/storage.py tests/test_access_codes.py .gitignore
git commit -m "feat: add single-use member access codes"
```

### Task 2: Replace workbench login while preserving roles and sessions

**Files:**
- Modify: `spark_web/server.py`
- Modify: `spark_web/static/app.js`
- Test: `tests/test_talk_login.py`
- Test: `tests/test_review_journey.py`

**Interfaces:**
- Consumes: `access_codes.consume(code, store=STORE, secret=SESSION_SECRET) -> str | None`.
- Produces: `_resolve_login_user(code: str) -> dict | None`; HTTP `POST /api/login` accepting `{access_code: string}`.

- [ ] **Step 1: Rewrite login tests to require codes and no Talk verification**

In `tests/test_talk_login.py`, issue a batch in `setUp`, then test each member:

```python
with patch.object(server.access_codes, "consume", wraps=server.access_codes.consume) as consume, \
     patch.object(server.forum, "verify_talk_credentials") as verify:
    user = server._resolve_login_user(self.codes[name.casefold()])
    self.assertEqual(user["forum_username"], name.casefold())
    verify.assert_not_called()
```

Retain tests for prebound `local-admin` administrator role, disabled accounts, empty input, and throttle. Replace outsider/password cases with wrong, used, revoked, and expired codes.

In `tests/test_review_journey.py`, issue codes for `hanssen` and `xingtianchunyan`; call `/api/login` with `{"access_code": code}`. Assert repeated use returns 403 and publishing still requires the Talk password.

- [ ] **Step 2: Run tests to verify they fail**

Run: `py -3.13 -m unittest tests.test_talk_login tests.test_review_journey -v`
Expected: FAIL because `_resolve_login_user` and `/api/login` still expect Talk credentials.

- [ ] **Step 3: Implement code-only login**

Import `SESSION_SECRET` and `access_codes`; remove `verify_talk_credentials` from the server import list. Replace `_resolve_login_user` with:

```python
def _resolve_login_user(code: str) -> dict | None:
    if not code.strip():
        return None
    name = access_codes.consume(code, store=STORE, secret=SESSION_SECRET)
    if name not in legacy.COMMITTEE_MEMBERS:
        return None
    return _ensure_talk_user(name)
```

Change `/api/login` to read only `access_code`, return the generic error `登录未通过：访问密钥无效、已使用、已过期或已撤销。`, and issue the existing session response. Update `_password_transport` wording to “访问密钥”.

Change `askTeamLogin` to display one password-style `access_code` input with `autocomplete="one-time-code"` and text explaining that the local administrator supplies a member-specific one-time code. Submit `{access_code}` and clear the input immediately. Update the transport warning from Talk password to access code.

- [ ] **Step 4: Run login and security tests**

Run: `py -3.13 -m unittest tests.test_talk_login tests.test_review_journey tests.test_security -v`
Expected: all tests PASS.

- [ ] **Step 5: Commit**

```bash
git add spark_web/server.py spark_web/static/app.js tests/test_talk_login.py tests/test_review_journey.py
git commit -m "feat: replace Talk login with one-time codes"
```

### Task 3: Issue codes automatically with the tunnel and verify the full service

**Files:**
- Modify: `spark_web/config.py`
- Modify: `spark_launcher.pyw`
- Modify: `tools/cloudflared_tunnel.py`
- Modify: `README_BROWSER.md`
- Modify: `SECURITY_AND_SETUP.md`
- Test: `tests/test_launcher.py`
- Test: `tests/test_access_codes.py`

**Interfaces:**
- Consumes: `access_codes.issue_batch(...)` and `config.ENV_PATH`, `config.SESSION_SECRET`.
- Produces: `config.update_https_origin(url: str, env_path: Path | None = None) -> None`; tunnel-created `current_access.txt` that contains the active URL and four new codes.

- [ ] **Step 1: Add failing launcher and CLI tests**

Move the existing HTTPS-origin tests to call `spark_web.config.update_https_origin`. Add a mocked tunnel test that patches `subprocess.Popen`, log URL discovery, `update_https_origin`, and `access_codes.issue_batch`, then asserts issuing occurs after the URL is known and no plaintext code is printed. Add a CLI test for `python -m spark_web.access_codes --url https://review.trycloudflare.com` using a temporary database/root through patched module constants.

- [ ] **Step 2: Run tests to verify they fail**

Run: `py -3.13 -m unittest tests.test_launcher tests.test_access_codes -v`
Expected: FAIL because origin persistence is still launcher-local and the tunnel does not issue codes.

- [ ] **Step 3: Implement orchestration and documentation**

Move `update_https_origin` unchanged except for its default `env_path = ENV_PATH` into `spark_web.config`; keep a thin imported alias in `spark_launcher.pyw` for compatibility.

After `cloudflared_tunnel.py` obtains the URL, call:

```python
config.update_https_origin(url)
issued = access_codes.issue_batch(
    url, store=storage.Store(), secret=config.SESSION_SECRET, root=ROOT,
)
print(f"访问域名与四把一次性密钥已写入：{issued['path']}")
```

Do not print `issued['codes']`. Update launcher help and the two Markdown documents to distinguish workbench access codes from Talk publishing passwords. If issuing fails, terminate the newly started tunnel process, report the error, and return nonzero so no unkeyed public endpoint is left running by this launcher.

- [ ] **Step 4: Run targeted and complete regression tests**

Run: `py -3.13 -m unittest tests.test_launcher tests.test_access_codes tests.test_talk_login tests.test_review_journey tests.test_security -v`
Expected: all targeted tests PASS.

Run: `py -3.13 -m unittest discover -s tests -v`
Expected: all tests PASS; no external Talk, Notion, or Cloudflare writes are performed.

- [ ] **Step 5: Commit**

```bash
git add spark_web/config.py spark_launcher.pyw tools/cloudflared_tunnel.py tests/test_launcher.py tests/test_access_codes.py README_BROWSER.md SECURITY_AND_SETUP.md
git commit -m "feat: issue access codes with quick tunnels"
```

### Task 4: Deploy from the feature branch and verify live authentication

**Files:**
- Runtime only: ignored `.env`, `spark_workbench.db`, `tunnel.url`, `tunnel.log`, `current_access.txt`.

**Interfaces:**
- Consumes: the completed module, login handler, and tunnel orchestration.
- Produces: a running local service and quick tunnel with four newly issued codes.

- [ ] **Step 1: Stop only the verified Spark service and old tunnel wrapper**

Match process command lines for `spark_web.server` and `tools/cloudflared_tunnel.py` in this runtime; stop those exact PIDs. Do not stop unrelated Python or Cloudflare processes.

- [ ] **Step 2: Restart the service and quick tunnel**

Run `py -3.13 -m spark_web.server --no-browser` as a persistent background task, then `py -3.13 tools/cloudflared_tunnel.py` as another persistent background task.

- [ ] **Step 3: Verify local and public responses and login security**

Request the local `/` and the new public `/`; expect HTTP 200. Read `current_access.txt` only for operational verification and do not include code values in logs or the response. Verify four distinct member entries, future expiry, a matching HTTPS origin, and no plaintext codes in `tunnel.log`.

- [ ] **Step 4: Confirm version and deliver**

Run `git status --short --branch`; expect the feature branch with no uncommitted source changes. Report the public URL and the local distribution-file path, with the reminder that codes expire and each works once.
