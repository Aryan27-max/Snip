# How Snip works

Snip is three programs (an API, a background worker and a web app) around four places to keep data. This page
shows the big picture, then follows the main flows from start to end: a signed-in request, a click on a short
link, background work, and "Login with Snip". The full version, with every queue and setting, is
[`../agent/architecture.md`](../agent/architecture.md).

## The big picture

```mermaid
flowchart TB
    people["A company's people<br/>in a browser"]
    outside["An outside app<br/>like XYZ"]
    visitor["Anyone opening<br/>a short link"]

    people --> web["Web app<br/>Next.js, port 3000"]
    outside -- "Login with Snip" --> web
    web -- "forwards /api/..." --> api["API<br/>FastAPI, port 8000"]
    visitor -- "GET /code" --> api

    api --> pg[("Postgres<br/>all the data")]
    api --> redis[("Redis<br/>link cache, rate limits")]
    api -- "clicks" --> kafka[["Kafka<br/>the click stream"]]
    api -- "emails" --> rabbit[["RabbitMQ<br/>background work"]]
    worker["Worker<br/>python -m worker"]
    kafka --> worker
    rabbit <--> worker
    worker --> pg
    worker --> mail["Mail server<br/>Mailpit on your machine"]
```

| Part | Its job |
|---|---|
| **Web app** (`frontend/`) | Every screen people use. It keeps no data of its own and passes every `/api/...` call to the API |
| **API** (`main.py`) | Every request: sign-up and sign-in, people, workspaces, links, reports, Login with Snip, and the public redirect |
| **Worker** (`worker.py`) | Everything that must not slow a request down: saving clicks, sending emails, notices, the audit log, reports, delayed jobs |
| **Postgres** | The source of truth. Row-level security keeps each company's rows apart |
| **Redis** | Short-lived things only: the short-link cache and the rate-limit counters. Losing it loses nothing that matters |
| **Kafka** | The click stream: every click, kept for 7 days, in order for each link |
| **RabbitMQ** | Work waiting to be done: emails, notices, reports, and messages that wait (30 days for Trash) |

You can run several APIs and several workers at once. They share everything through Postgres, Redis and the two
brokers.

## A signed-in request

The browser only ever talks to the web app, which passes `/api/...` calls on to the API. So the browser sees one
address, and its session cookie simply works.

```mermaid
sequenceDiagram
    participant B as Browser
    participant W as Web app
    participant A as API
    participant P as Postgres
    B->>W: GET /api/links, with the session cookie
    W->>A: GET /links
    A->>A: who is it? look up the cookie's hash in sessions
    A->>A: may this role see links?
    A->>P: SELECT the links, as this person in this company
    Note over A,P: row-level security returns only this company's rows
    P-->>A: the rows
    A-->>B: 200 with the links, through the web app
```

Inside the API, a request passes four layers:

1. **`middleware/`** checks who is signed in (the `snip_session` cookie), the anti-forgery header on every change
   (`X-CSRF-Token`), and the person's rate limit.
2. **`routes/`** checks the input and whether the person's role may do this.
3. **`services/`** does the work: the rules and the queries. The worker uses these same functions.
4. **`database/`** holds the tables. Every transaction tells Postgres which company and person is asking.

**Keeping companies apart.** Postgres itself filters every query by company, with row-level security. The app
connects as `snip_app`, an ordinary account that can't switch it off. So even a query that forgets
`WHERE company_id = …` can't show another company's data. Another company's link answers 404, as if it didn't
exist.

**Errors** always look the same: `{"status_code": 403, "error": "FORBIDDEN_ROLE", "message": "…"}`. The web app
shows the message and acts on the code.

## A click on a short link

A short link like `http://localhost:8000/spring-sale` goes straight to the API, with no sign-in and no web app.
The visitor must get their 302 at once, so nothing slow happens on the way.

```mermaid
sequenceDiagram
    actor V as Visitor
    participant A as API
    participant R as Redis
    participant K as Kafka
    participant W as Worker
    participant P as Postgres
    V->>A: GET /spring-sale
    A->>R: within the rate limits? which link is it?
    Note over A,R: not in the cache: ask Postgres once, keep the answer 5 minutes
    A->>K: the click, with its own id
    A-->>V: 302 to the destination
    W->>K: read up to 200 clicks
    W->>P: save them, skipping ids already saved
    W->>K: done up to here
```

- **Fast:** the redirect reads Redis and hands the click to Kafka. It waits for Kafka at most 200 ms and never
  waits for Postgres.
- **Exactly one row per click:** every click gets its own id when it happens. The worker saves a batch, and only
  then tells Kafka it's done. If it crashes in between it reads the batch again, and the ids stop a click being
  saved twice.
- **Kafka down?** Clicks wait in the API's memory (up to 20,000 per API process) and are sent again every second.
  If even that fills up, further clicks are counted and logged as lost, never dropped silently.
- **Always a 302, never a 301.** Browsers keep a 301 forever, so later clicks would never reach Snip and the
  destination could never change. An edited link sends the very next request to its new place.
- **Limits:** one visitor may open 300 short links a minute, and one link may be opened 5,000 times a minute by
  everyone together. Over either, the visitor gets a "too many requests" page. When a link goes over its own
  limit, its owner and its workspace's coordinators are told.
- **Private:** a click saves when, where from (`instagram`, a site's name, or `direct`), the device and the
  country, but never the visitor's IP: only a keyed hash of it, to count unique visitors.

## Background work

Emails, notices, the audit log and reports all run in the worker, through RabbitMQ. A request only says what should
happen, and goes on.

```mermaid
flowchart LR
    change["A change,<br/>like sharing a link"] -- "saved in one<br/>transaction" --> outbox[("outbox table")]
    outbox -- "relay, every 0.5 s" --> events{{"RabbitMQ<br/>events"}}
    events --> notices["Notifications"]
    events --> audit["Audit log"]
    events --> reports["Reports"]
    asks["A sign-in code,<br/>an invite"] --> email[["email.send<br/>by priority"]]
    notices --> email
    email --> sender["Email sender"]
    sender --> mail["Mail server"]
```

- **The outbox.** A change and the news of it (an "event") are saved in the same transaction, so there is never
  one without the other. The worker then sends waiting events to RabbitMQ. If RabbitMQ is down, they just wait.
- **Each piece of work is done once.** A message can arrive twice (that's how brokers work). Each consumer writes
  down which messages it has handled, in the same transaction as the work, and skips a second copy. One share
  makes exactly one notice, one email and one audit row.
- **Codes go first.** Emails wait in a priority queue: sign-in codes and password resets jump ahead of everything
  else, so a code never waits behind a big batch of report emails.
- **Retries.** An email that fails is tried again after 10 seconds, 1 minute and 10 minutes. After that it's parked
  in a dead-letter queue with the reason, and shows as Failed on the admin's Email log, which has a Retry button.
  A report that fails is retried too, then marked failed.
- **RabbitMQ down?** The API sends emails itself, directly to the mail server.

## Waiting without cron

Some work must happen later: erasing a link 30 days after it went to Trash, or reminding someone a day before a
share ends. Snip sends a message that waits in RabbitMQ until it's due, instead of running a timer job.

```mermaid
sequenceDiagram
    actor M as Member
    participant A as API
    participant Q as RabbitMQ
    participant W as Worker
    M->>A: move the link to Trash
    A->>Q: erase this link in 30 days, if it's still in Trash
    Note over Q: 30 days later
    Q->>W: the message
    W->>W: still in Trash since then? erase it. Restored? do nothing
```

A message can't be taken back out of a queue, so it carries what was true when it was sent, and the worker checks
that it still is.

## Login with Snip

Snip is a sign-in provider ("OpenID Connect") for other apps, the way "Sign in with Google" is. A company registers
its apps in **Snip Cloud**, and chooses who may sign in to each.

```mermaid
sequenceDiagram
    actor P as Person
    participant X as XYZ app
    participant S as Snip
    P->>X: press Login with Snip
    X->>S: send the browser to Snip, with a PKCE challenge, a state and a nonce
    P->>S: sign in, press Allow
    S-->>X: back to XYZ with a one-time code
    X->>S: swap the code, the app's secret and the PKCE verifier for an ID token
    S-->>X: an ID token, signed with Snip's private key
    X->>X: check the signature with Snip's public keys, and every claim
    X-->>P: signed in to XYZ
```

- The code works once, for 60 seconds, and only at the exact address the app registered.
- The ID token says who the person is (`sub`, `email`, `name`) and their tag on the app (`admin` or `viewer`).
  It lasts 10 minutes; the app then keeps its own session.
- Snip signs with one key, kept in a file, never in git. Apps find the public half at
  `/.well-known/jwks.json`.

## Where the data lives

| Store | Holds | If it's lost |
|---|---|---|
| Postgres | Everything that must last: companies, people, links, clicks, shares, logs, reports | Real data: back it up |
| Redis | The link cache and rate-limit counters | Nothing that matters: it fills again |
| Kafka | Clicks, for 7 days | Clicks not yet saved to Postgres |
| RabbitMQ | Work not yet done | Emails, notices and jobs still waiting |
| Files | Built reports; Snip's signing key | Reports can be asked for again; a new key signs people out of outside apps |

## When something is down

Snip was tested by switching each part off on purpose ([`../agent/load-lab.md`](../agent/load-lab.md)).

| Down | What happens |
|---|---|
| Postgres | Requests that need it answer 503. Short links still in Redis's cache keep working, and their clicks wait in Kafka |
| Redis | Short links are looked up in Postgres instead. Sign-in is refused until it's back, because its limits can't be counted |
| Kafka | Clicks wait in the API's memory and are sent when Kafka is back. Redirects stay fast |
| RabbitMQ | Events wait in the outbox, and the API sends emails itself |
| The worker | Nothing is lost: clicks wait in Kafka and work in RabbitMQ, and it all runs when the worker is back |
| The mail server | Emails are retried, then shown as Failed on the Email log, ready for Retry |

`GET /health` shows the state of every part: the database, Redis, the worker, both brokers, and how much waits in
each queue.

## Two switches

`REDIRECT_MODE` and `RATE_LIMIT_BACKEND` are both `redis` by default. Set to `postgres`, every click is saved to
Postgres before the 302, and the rate limits are counted in a Postgres table. That's the design the product brief
started from. It was kept so the load test could compare the two: at 1,000 users the Postgres design was more than
three times slower (p95 761 ms against 221 ms).
