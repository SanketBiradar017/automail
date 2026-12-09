# Google OAuth production verification — AutoMail AI

Audience must be **External**, status **In production**, and the app **verified** before
more than 100 users can sign in without Google's "unverified app" block.

## 1. Scope tiers (why send-only is the launch plan)

| Scope | Google tier | Used for | Requested |
|---|---|---|---|
| `gmail.send` | Sensitive | Send / schedule emails the user composes | **Always (required)** |
| `userinfo.email`, `userinfo.profile`, `openid` | Non-sensitive | Sign-in, show account | Always |
| `gmail.readonly` | **Restricted** | Inbox, Sent, Reply Assistant, reply/bounce tracking, follow-ups | **Optional**, only if `ENABLE_GMAIL_READ=true` |
| `contacts.readonly`, `contacts.other.readonly` | Sensitive | Sender photos in Inbox | Optional, only with read features |

**Launch send-only** (`ENABLE_GMAIL_READ=false`, the default): only `gmail.send` is a
sensitive scope → standard verification, **no CASA security assessment**. Read features
turn themselves off per user (HTTP 403 `read_scope_required`, UI hidden). When you later
want read features, add `gmail.readonly` to the consent screen, set `ENABLE_GMAIL_READ=true`
and complete restricted-scope verification (CASA).

## 2. Cloud Console setup
1. Auth Platform → Branding: app name, logo (`frontend/brand/final/automail-logo.png`, 120×120 min), support email,
   **Application home page** (`https://YOURDOMAIN/`), **Privacy policy** (`https://YOURDOMAIN/privacy`),
   **Terms** (`https://YOURDOMAIN/terms`), **Authorized domains** (your domain, verified in Search Console).
2. Data Access: add exactly the scopes in the table you will request, nothing more.
3. Clients: **Web application**, JS origin `https://YOURDOMAIN`, and **two** redirect URIs:
   - `https://YOURDOMAIN/api/auth/callback` — connecting a Gmail account for sending (Gmail scopes).
   - `https://YOURDOMAIN/api/auth/google/callback` — optional "Continue with Google" sign-in (openid/email/profile only).
4. Audience → External → **Publish app** → submit for verification.

## 3. Fill in before submitting
- `frontend/legal/privacy.html` and `terms.html`: replace every `[BRACKETED]` placeholder. The policy already contains the
  Limited Use statement and the deletion path; keep it accurate if behaviour changes.
- Domain must serve the app over HTTPS (see docker-compose + Caddy).

## 4. Scope justifications (paste into the form)
- **gmail.send** — "AutoMail AI drafts emails with AI and sends only the messages the user composes, schedules or explicitly
  approves from their own Gmail account. No message is sent without user action or a user-created schedule."
- **gmail.readonly** (only if enabled) — "Optional. Used to display the user's Inbox/Sent, to let the user generate a reply to a
  selected thread, and to detect replies/bounces so scheduled follow-ups are not sent to people who already responded.
  Mailbox content is read on demand and not stored."

## 5. Demo video (YouTube, unlisted) must show
1. The OAuth consent screen with the app name and the **client ID** visible in the URL.
2. Granting permissions; the app UI after sign-in.
3. Each requested scope's feature working end-to-end (compose → send → arrives in Gmail; for read: inbox, reply, follow-up).
4. Where the user can disconnect and **delete their data** (footer "Delete my data").
5. The privacy-policy link on the sign-in screen.

## 6. How the app meets Google's data requirements
- Per-user sessions and **per-user encrypted tokens** (Fernet); no shared mailbox.
- Strict tenant isolation (every query filtered by owner; foreign ids return 404). Covered by `tests/`.
- Minimum scopes; granular consent respected (declining read keeps the app working in send-only mode).
- User-initiated **disconnect** (revokes at Google) and **delete my data** (`DELETE /api/auth/account`).
- No sale of data, no ads, no human reading of Gmail data, no AI-model training on Gmail data (stated in the policy).

## 7. Production checklist
`SESSION_SECRET`, `TOKEN_ENCRYPTION_KEY` (back it up!), HTTPS, one uvicorn worker, Postgres via `DATABASE_URL`,
`OAUTH_REDIRECT_URI` set explicitly, `pytest` green in CI.

## 8. Accounts vs Gmail (how the two Google flows differ)
| Flow | Route | Scopes | Needs a session? | Effect |
|---|---|---|---|---|
| Google **sign-in** (optional login method) | `/api/auth/google/login` → `/api/auth/google/callback` | openid, email, profile | No | Creates/links the AutoMail account and signs in. Stores no tokens. |
| **Connect Gmail** (sending authorization) | `/api/auth/login` → `/api/auth/callback` | `gmail.send` (+ optional read) | **Yes** — bound to the account that started it | Stores that account's encrypted Gmail tokens. Never changes who is signed in. |

Email+password accounts must verify their address (emailed single-use link, 24 h) before they can sign in;
passwords are salted scrypt hashes; failed logins are rate-limited; password reset ends every session.
One Gmail address can be connected to only one AutoMail account.
`APP_ENV=production` requires SMTP to be configured (otherwise registration returns 503 rather than logging links).

## 9. What a customer actually does (nothing to configure)
Open the app → **Continue with Google** → Google's consent screen → they're signed in, Gmail is connected, and they can send.
That is one click (`/api/auth/google/login?gmail=1`): a single consent covers sign-in *and* `gmail.send`.
Customers never touch Google Cloud; the Cloud Console setup in section 2 is done once by you.

What decides the customer experience is the consent screen's **publishing status**:

| Status | Who can sign in | What they see |
|---|---|---|
| Testing | Only emails you add as test users (max 100); tokens expire after 7 days | Works, but you must add every user — not usable for a public launch |
| **In production, unverified** | Anyone, up to 100 users total | "Google hasn't verified this app" → Advanced → Continue. Fine for a soft launch |
| **In production, verified** | Anyone, unlimited | Normal consent screen, no warning |

So: set Audience to External → **Publish app** now (no test-user list needed), then submit for verification
(sections 2–5) to remove the warning and the 100-user cap.
