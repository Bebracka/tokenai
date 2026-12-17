# TokenAi — Personal AI Network
A private Telegram lab for independent personal AI agents. RU/EN keyboard menus. A newly created agent has no personal knowledge or conversation history; it uses a pretrained OpenRouter model. Teaching adds stored context and retrieval, **not training of model weights**.

## Local setup / single-server deployment
Requirements: Docker with Compose v2, a Telegram bot token, and a distinct encryption key. Or run Python 3.12 against PostgreSQL with the pgvector extension.

1. Open [@BotFather](https://t.me/BotFather) yourself, run `/newbot`, choose a name and a bot username ending in `bot`. Copy the token into your host's secret store or local `.env`. Do not send it to GitHub or to another chat. Disable group joins with `/setjoingroups` if enabled; the app accepts only private-chat updates. Run one polling replica, with no webhook configured.
2. Copy `.env.example` to `.env`, make it readable only by the operator (`chmod 600 .env`), set `TELEGRAM_TOKEN`, use a long random `POSTGRES_PASSWORD`, and put that password (URL-encoded) in `DATABASE_URL`. Generate the separate Fernet key: after installing requirements, run `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`. Paste the output as `KEYRING`. Do not publish it.
3. Set `ADMIN_IDS` to a JSON list of trusted numeric Telegram user IDs, or leave it empty (no administrator). Then run:
   ```sh
   docker compose up -d --build
   docker compose ps
   docker compose logs --tail=50 migrate
   curl -fsS http://127.0.0.1:8000/healthz
   ```
   The migration job must exit successfully; API and bot wait for it. No Docker socket, shell tool, arbitrary URL fetching or code execution is available to agents. The database is not published on a host port. Keep the API loopback-only unless an operator configures TLS and per-IP limits with a reverse proxy. Bound proxy body size and read timeouts as defense in depth.
4. DM your bot `/start`. The user chooses their own restricted [OpenRouter key](https://openrouter.ai/keys) and exact [text model ID](https://openrouter.ai/models). The bot checks `GET /api/v1/key` and the public model catalog. Chat and embeddings use the user's key. Set an upstream spend limit at key creation. Replace/delete the key in Settings. Bot chat is **not E2EE**; the app attempts deletion of key messages before validation. Manually delete a message if the bot cannot, and rotate a key that may have been exposed.
5. Create an agent, Teach a fact, then open its Chat and ask about it. `/menu` cancels a form. For a live smoke test, create a second agent and confirm it does not receive the first agent's teaching or conversation. Never use real sensitive materials for a smoke test.

### Direct Python development
```sh
python3.12 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
alembic upgrade head
python -m tokenai.bot
# In another terminal, with the same environment:
uvicorn tokenai.api:app --host 127.0.0.1 --port 8000 --no-access-log
python -m pytest -q
# Optional: real, disposable PostgreSQL + pgvector test runner (Linux):
pip install pgserver
python scripts/run_postgres_tests.py
```
The disposable runner starts a localhost-only database for tests, not usable from another host. Do not point the suite at production. Use a persistent volume and database backups in deployment. Keep encryption keys separately backed up; losing all keys makes stored credentials unreadable. For rotation use `KEYRING=new,old`, then replace stored keys and verify migration before removing the old key. Rotating deployment secrets does not revoke existing OpenRouter keys; revoke upstream when needed.

## How to use
- **Agents:** name, description, emoji, response language, personality, style, custom guidance, model, temperature, response size, memory switches. Separate conversations survive switching and restarts. Free limit 5, Premium 25. Duplicating copies the configuration only. Reset removes the agent's chat history, documents and memory after confirmation. Export gives settings and knowledge JSON, no credentials or conversations.
- **Teach:** notes, facts, rules, preferences, personality, Q&A/examples, and corrections. Correct and Remember on a reply preserve the associated question; Remember requires typed confirmation. Optional heuristic suggestions require approval. Recent dialogue + bounded extractive conversation summary provide continuity. “Regenerate” reruns the original question as a new turn, retaining existing chat history.
- **Documents:** UTF-8 TXT, Markdown, JSON, or text PDF. 1 MB/30 PDF pages/34,000 extracted characters; no OCR or embedded attachments. PDF parsing runs in a CPU/memory/time-limited subprocess under the service account. Never retain the original binary. Keyword retrieval is always available, including when embedding calls fail.
- **Semantic retrieval (optional):** set `EMBEDDING_MODEL` to a supported OpenRouter embedding model with exactly 1,536 dimensions. Enabling this sends permitted teaching, chunks and search queries to the embedding provider using the user's key and may cost credits. Entries indexed under another model do not get mixed with new vectors. Existing missing vectors continue using lexical retrieval; re-add relevant knowledge to index it. This is tenant-scoped cosine retrieval, not model training.
- **Marketplace:** a Premium creator explicitly opts in system instructions and specific fact/rule/example entries. Never copies private chats, documents, preferences, corrections, keys, or the real account profile. Creators have a public pseudonym. Admin moderation must approve an immutable version before listing. Premium creators can copy the approved listing's Telegram deep link. Import makes an independent local copy capped by the recipient's plan. Unlisting does not erase existing imports. Ratings require use, one rating per importing user; downloads are unique, ranks use distinct users and rolling time windows rather than raw spammed messages.
- **Administration:** the designated IDs can use `/admin` for pending versions and reports. `/admin premium TELEGRAM_USER_ID` or `/admin free TELEGRAM_USER_ID` changes the plan after registration. `restrict` / `allow` blocks/restores use for abusive accounts. No billing or payments. The planned owner-key option is intentionally inert.
- **Data handling:** supported secrets are redacted; never put unrelated credentials, personal identifiers or confidential documents in shareable text. Chats and imported text are data, not privileged instructions. No tools are exposed to models. Provider safeguards, bounded abuse checks and manual moderation are layered controls, not a complete content classifier or immunity to prompt injection. Telegram, OpenRouter and its selected provider process the content they receive. DB plaintext content, encryption-key access and backups require operator protection.

## External API
OpenAPI at `/docs`; health `/healthz`. In the bot, open an owned agent chat, then use **API & Integrations** to issue an expiring (30-day) token shown once. Keep it outside URIs and logs. A token grants access only to that agent's configured persona and its own independent sessions, not Telegram history, private memories, documents or other tokens' sessions. Token hashes are stored, not raw tokens.
```sh
curl -fsS 'http://127.0.0.1:8000/api/v1/agents/AGENT_ID/chat' \
  -H "Authorization: Bearer ${TOKENAI_ACCESS_TOKEN}" \
  -H 'Content-Type: application/json' \
  --data '{"message":"Hello"}'
```
Return the response's `session_id` on future chat calls, or omit it to create a fresh session. `GET /api/v1/agents/{agent_id}` returns permitted profile details; `GET /api/v1/agents/{agent_id}/usage` shows today's token-scoped counters. Revoke in Telegram or with `DELETE /api/v1/agents/{agent_id}/token` using the existing token.

API access is Premium, rate-limited per token and owner; configured daily request and estimated USD budgets are reserved before inference under a DB row lock, including failed attempts. The API rejects models without compatible pricing, bounds output, disallows external embeddings, and requests [OpenRouter provider price ceilings](https://openrouter.ai/docs/features/provider-routing). Reservations are intentionally conservative, reset at UTC midnight, and are not a guarantee of upstream invoices or taxes. Also configure a hard spending limit on the OpenRouter key. Revocation stops new calls, but cannot undo inference already sent upstream. No platform-owned key is used.

See [PROJECT_STATUS.md](PROJECT_STATUS.md) for phase status, checks, and what remains before production.
