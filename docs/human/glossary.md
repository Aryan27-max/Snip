# Glossary

The words Snip and its docs use, in plain language.

| Word | Means |
|---|---|
| **301, 302** | Answers that send the browser to another address. A 301 is "moved for good", and browsers keep it forever; a 302 is "over there for now". Short links always answer 302, so Snip sees every click and a link's destination can change |
| **AC (acceptance criterion)** | One of the PRD's 24 checks, AC1 to AC24, that prove a feature works. Each is proved by a test or a load-test report |
| **Admin** | The company role that runs the company: people, Snip Cloud, the logs. Admins don't see links |
| **Alias** | A short link's code that you choose yourself, such as `spring-sale`, instead of a random one |
| **Audit log** | The record of who did what, and when. Rows can only be added, never changed or deleted |
| **Bot (link preview)** | A program that fetches a link to draw its card in a chat app, such as WhatsApp's or Slack's. Saved, never counted as a click |
| **Click buffer** | Where an API process keeps clicks while Kafka can't take them: up to 20,000, sent again every second |
| **Click writer** | The worker's part that reads clicks from Kafka and saves them to Postgres in batches of up to 200 |
| **Client ID, client secret** | An app's name and password in Snip Cloud. The secret is shown once and kept only as a hash |
| **Code** | Either a short link's code (the part after the `/`), or a 6-digit sign-in code sent by email |
| **Company** | One customer of Snip, identified by its email domain. Snip keeps each company's data apart |
| **Consent** | Pressing "Allow" the first time an app asks to sign you in with Snip. Remembered, so it's asked once |
| **Consumer** | A part of the worker that takes messages from one RabbitMQ queue and does their work |
| **Coordinator** | The company role that runs workspaces and may change any link in the ones they coordinate |
| **CSRF** | A forged request sent from another website using your cookies. Snip stops it by asking for the `X-CSRF-Token` header on every change, which other sites can't make |
| **Dead-letter queue (DLQ)** | Where a message goes after its last retry fails, with the reason: `email.send.dlq`, for example. Nothing is lost silently |
| **Delayed job** | Work that must happen later, like erasing a link 30 days after it went to Trash. It's a message that waits in RabbitMQ until it's due |
| **Discovery document** | The page where an app finds everything about Login with Snip: `/.well-known/openid-configuration` |
| **Email log** | The admin's list of every email Snip tried to send, and how it went, with Retry |
| **Event** | A message saying something happened, such as `link.shared`. It has its own id, a type, the company and the details |
| **Exactly once** | Doing each piece of work once, even when its message arrives twice. Snip writes down every message it handled |
| **Exchange** | RabbitMQ's sorting office: it passes each message to the queues that asked for its kind |
| **Hash** | A one-way fingerprint of a value. Snip stores hashes of passwords, tokens and codes, never the values themselves |
| **HMAC, keyed hash** | A hash that also needs a secret key (`JWT_SECRET`), so nobody without the key can recompute it. Used for sign-in codes and visitors' IPs |
| **ID token** | The signed note an app gets from Login with Snip, saying who the person is. Valid for 10 minutes |
| **Idempotency key** | A random value sent with a request (`Idempotency-Key`), so the same request sent twice makes one link or one report |
| **Invite link** | The emailed link that lets an invited person choose their password. It works once |
| **Issuer** | The exact address Snip calls itself in Login with Snip: the web app's address plus `/api`, so `http://localhost:3000/api` on your machine. Apps check it in every ID token |
| **JWKS** | Snip's public keys, at `/.well-known/jwks.json`. Apps use them to check an ID token's signature |
| **`JWT_SECRET`** | The server's main secret. It keys the CSRF values, the sign-in codes' hashes, the sealed emails and the IP hashes |
| **Kafka** | The message system that carries clicks. It keeps them for 7 days, in order for each link, and can play them again |
| **Login with Snip** | Snip as a sign-in provider for other apps, like "Sign in with Google". Standard OpenID Connect |
| **Member** | The company role that makes links and changes their own |
| **Migration** | One step that changes the database, in `alembic/versions/`. There are 21, never edited |
| **Module** | A part of the PRD: Module 2 is the product, Module 3 is Redis, Module 4 is message queues |
| **Notification** | A notice for one person, in the app and, for some kinds, by email |
| **Offset** | How far a reader has got in Kafka. The click writer moves it on only after Postgres has saved the clicks |
| **OIDC, OpenID Connect** | The standard Login with Snip follows, the same one Google and Microsoft sign-in use |
| **Operator** | The company that runs Snip itself (`OPS_COMPANY_DOMAIN`). Only its admins see System health |
| **Outbox** | A table where a request saves its events, in the same transaction as its change. The worker then sends them to RabbitMQ, so an event can't be lost or sent for a change that never happened |
| **Partition** | One of the 3 lanes of Kafka's `clicks` topic. A link's clicks always use the same lane, so they stay in order |
| **Phase** | One step of the build, numbered 0 to 33. `Phase N` notes in the code say when something came |
| **PKCE** | A one-time secret an app makes for each sign-in, so a stolen code is useless to anyone else |
| **PRD** | The product requirements document Snip was built from. Its requirement ids (`FR-L2`, `AC8` …) appear in the code |
| **Preview page** | A short link with `+` at the end (`/spring-sale+`): shows where it goes, without going |
| **Priority** | The order emails are sent in: sign-in codes and resets first, bulk mail last |
| **Project** | One app registered in Snip Cloud, with its secret, its addresses and its people |
| **QR code** | A square barcode holding the short link. It keeps working when the link's destination changes |
| **Queue** | A line of messages waiting in RabbitMQ for one consumer |
| **RabbitMQ** | The message system for background work: emails, notices, the audit log, reports and delayed jobs |
| **Rate limit** | A cap on requests in a time window, such as 300 short links a minute per visitor. Over it: 429 |
| **Redirect** | What a short link does: answers 302 with the destination's address |
| **Redis** | A fast in-memory store, for the short-link cache and the rate-limit counters |
| **Relay** | The worker's job that sends events from the outbox to RabbitMQ, every half second |
| **Retry queue** | Where a failed message waits for a while (10 seconds, 1 minute, 10 minutes) before it's tried again |
| **Row-level security (RLS)** | Postgres rules that let each request see only its own company's rows, whatever query it runs |
| **Session** | One signed-in browser. The browser holds a random secret in a cookie; Snip keeps only its hash |
| **Share** | One link given to one Viewer until an end date |
| **Short link** | A Snip address such as `http://localhost:8000/spring-sale` that sends visitors to a longer one |
| **Sliding window** | How Snip counts rate limits: over the last minute as it moves, so there's no double burst when a new minute starts |
| **Snip Cloud** | Where a company registers its own apps for Login with Snip |
| **`snip_app`** | The ordinary database account the API and the worker use. Row-level security applies to it, and it can't switch it off |
| **State, nonce** | Random values an app sends with a sign-in and checks on the way back, so it can't be tricked into accepting someone else's sign-in or an old token |
| **System health** | The operator's page showing every queue, the click backlog and warnings |
| **Topic** | A named stream in Kafka. Snip has one: `clicks` |
| **Trash** | Where a deleted link waits 30 days, not working, until it's erased or restored |
| **ULID** | The id every click and event gets: 26 characters, unique, and sortable by time |
| **vhost** | A separate space inside RabbitMQ: `snip` for the app, `snip_test` for the tests |
| **Viewer** | The company role that only looks: links in their workspaces, single links shared with them, and stats |
| **Worker** | The background program (`python -m worker`) that does everything a request shouldn't wait for |
| **Workspace** | A group of links for one team or campaign, with its own people and their roles there |
| **XYZ** | The example app in `xyz/` that signs people in with Login with Snip |
