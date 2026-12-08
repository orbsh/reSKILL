# 0004 — Authentication belongs to reflux; SkillForge verification moves into reSKILL

English | [简体中文](0004-auth-in-reflux.zh-CN.md)

Status: **Accepted** (2026-12-07), **landed**: `AuthFlow` (static/token) in `src/reskill/extensions/auth/flow.py`, the `api.login` contribution from the packaged `reskill/extensions/auth`, the reflux `login` seam, and a custom login page. The auth extension registers no old server routes; `/ext/call` is not retained. See `tests/test_auth.py` for integration tests. The auth implementation is claimed by the extension; see ADR 0005.

## 1. Context

SkillForge authentication is an extension:

- `auth.authenticate` extracts credentials from HTTP request headers/cookies/query;
- it returns `AuthResult`, which `server/auth.py` turns into `AgentContext`;
- `auth:request:me` is exposed to the frontend through `/ext/call`;
- token storage and request entry points are both FastAPI adapter layers.

reflux has its own login seam, token table, `auth=True` gate, and device identity. If both coexist, there will be two identity sources, two token systems, and two login pages.

## 2. Decision

- Identity, tokens, the login page, and logout all belong to reflux.
- Move parameter verification from SkillForge's auth extension into `reskill/extensions/auth/flow.py`, called by `@app.hooks.login()`.
- Do not keep `auth` as a core registration branch; the packaged `reskill/extensions/auth` claims the implementation, and `auth:request:me` has no equivalent.
- `ctx.user` and `ctx.session` are the identity sources for `AgentContext`.
- Deployments that need external tokens pass the token through the reflux login form or `ctx.query`; do not retain a header-reading path.

## 3. Shape

```python
@app.hooks.login()
async def login(ctx, credentials, mode):
    result = await verify(
        token=credentials.get("token"),
        query=ctx.query,
        mode=mode,
    )
    if result is None:
        return (False, "authentication failed")
    return (True, result.user_id, {"metadata": result.metadata})
```

`verify()` keeps SkillForge's two existing modes:

- `static`: configured identity; login only confirms it;
- `token`: verify a token supplied by an external system.

The only change is the credential source: headers/cookies become reflux credentials/query. The token itself is no longer stored in SkillForge's token table; after a successful login, reflux issues its own opaque token.

## 4. User and session

- `ctx.user` → `AgentContext.user_id`.
- The `info` returned at login is stored in the reflux session; extensions read roles/tenants from `ctx.session`.
- `ctx.data["session_id"]` stores the current chat session; reconnects restore it from page parameters or the store.
- Session recovery for the same user across devices is a business decision; reflux only guarantees consistency within one connection.

## 5. Consequences

Positive:

- One login flow, one token system, and one gate.
- Pages and uplinks use `ctx.user` directly; each handler does not need to parse headers.
- SkillForge auth code can drop its FastAPI adapter and keep only pure verification functions.

Costs:

- Old clients that depend on an `access-token` header or cookie cannot log in directly; this is expected in shape A.
- If a deployment must inject identity from a reverse proxy, reflux needs a controlled request context, or the proxy must complete login first; this ADR does not implement it.
- Logout, token expiry, and multi-device revocation belong to reflux's token table; SkillForge's old token table no longer participates.

## 6. Rejected options

- **Keep the SkillForge auth extension plus a FastAPI adapter**: requires two identity sources and violates single-login.
- **Read raw headers again inside reflux**: reflux's `verify` only receives credentials/query/device; extending the protocol just for auth would make browser request headers a framework fact, beyond the necessary scope.
- **Let each page handler verify independently**: repetitive, easy to miss, and scatters gate semantics.
- **Keep `/ext/call`'s `auth:request:me`**: shape A has no external extension call surface; keeping it preserves the old frontend contract.