# Deploying AutoMail AI

## 1. Google Cloud (once)
1. Project with the **Gmail API** enabled. Consent screen: **External**, publishing status **In production**.
2. Branding: app name, support email, **Privacy** `https://YOUR_DOMAIN/privacy` and **Terms** `https://YOUR_DOMAIN/terms`, authorized domain = your domain.
3. Data access scopes: `gmail.send`, `openid`, `email`, `profile` (send-only; no restricted scopes).
4. Client: **Web application** with redirect URIs
   `https://YOUR_DOMAIN/api/auth/callback` and `https://YOUR_DOMAIN/api/auth/google/callback`.
5. Until Google verifies the app, it is capped at 100 users and shows an "unverified" warning
   (see `docs/OAUTH_VERIFICATION.md`).

## 2. Server
Needs Docker + a domain whose DNS A record points at the server; ports 80 and 443 open.

```bash
git clone <your repo> && cd automail
cp .env.production.example .env        # fill every value
# generate secrets:
python3 -c "import secrets; print(secrets.token_urlsafe(48))"                       # SESSION_SECRET, POSTGRES_PASSWORD
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"   # TOKEN_ENCRYPTION_KEY
docker compose up -d --build
docker compose logs -f app
```

The app **refuses to start** in production if a required setting is missing and prints which one.

## 3. Verify
- `https://YOUR_DOMAIN/healthz` returns `{"status":"ok"}`.
- Register a new account: the verification email arrives, the link signs you in.
- Continue with Google: consent, Gmail connected, send a test mail.
- `/docs` and `/openapi.json` return 404 (disabled in production).

## 4. Rules you must keep
- **One worker only.** OAuth state, the scheduler and the login rate limiter are in-process.
- **Back up** the Postgres volume and keep `TOKEN_ENCRYPTION_KEY` safe: losing it makes every stored Gmail token unreadable (users just reconnect).
- Never commit `.env`; rotate any secret that was ever committed.
- After first admin login, remove `ADMIN_BOOTSTRAP_PASSWORD` from `.env`.
