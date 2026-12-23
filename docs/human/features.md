# What Snip does

Every feature, in plain words: who may use it and how it behaves. For the screens, see
[`../agent/frontend.md`](../agent/frontend.md); for the calls behind them, [`api.md`](api.md).

## Companies and roles

A company is identified by its work email domain: `example.com`, one company per domain. Free providers such as
gmail.com can't start one, and everyone in a company has an address on its domain. Each person has one of four
roles:

| Role | What they do |
|---|---|
| **Admin** | Runs the company: invites and manages people, registers apps in Snip Cloud, reads the Email log and the Audit log. Admins don't see workspaces or links, and always sign in with a password and an emailed code |
| **Coordinator** | Runs workspaces: makes and archives them, chooses who's in them, and may change, share and restore any link in the workspaces they coordinate. Can also use Snip Cloud |
| **Member** | Makes links in their workspaces, and changes, shares and restores their own |
| **Viewer** | Sees the links in their workspaces, and single links shared with them, with their stats |

Everyone but admins can see click stats and ask for reports. The admins are the people who signed the company up:
invites and role changes only deal in coordinators, members and viewers.

**Workspace roles.** Inside each workspace a person is a coordinator, member or viewer of that workspace, never
higher than their company role. A coordinator can be a plain member in someone else's workspace.

## Signing in

| Who | How |
|---|---|
| Coordinators, members, viewers | A password; or an emailed 6-digit code alone; or Google |
| Admins | A password and then an emailed code; or Google and then a code. Never a code alone |

- **Passwords:** 12 to 128 characters. Not a common or easily guessed one, and not containing your name, your
  email's name or the company's. Long passphrases work well.
- **Codes:** 6 digits, for 10 minutes, used once. 5 wrong tries lock the code; a new one can be asked for after a
  minute.
- **Sessions** last 12 hours at most, or end after 30 minutes without use. **Sign out everywhere**, on the Account
  page, ends every session you have.
- **Forgot password:** a reset code by email, then a new password. There is no "change password" while signed in:
  a reset is the only way, and it signs you out everywhere and emails you that the password changed.
- **Google** signs in people who already have an account, matched by their work email. It never makes one.
- **Nothing gives an account away:** a wrong email and a wrong password get the same answer, in the same time.
  Asking for a code or a reset says the same whether or not the account exists.
- **Limits:** 5 sign-in tries per email and 20 per IP address in 15 minutes; once signed in, 120 requests a minute.

## People (admins)

- **Invite** someone by email, with a name, a role and an optional note. The link works for 24, 48 or 168 hours, and
  once. The admin who sent it is reminded 6 hours before it ends. You can preview the email first.
- **Manage invites:** resend (a new link replaces the old one, up to 5 a day), revoke, or invite again after one
  expired.
- **Disable** someone, with a reason: every session they have ends at once, and they can't sign in until they're
  enabled again. Their links stay, and a coordinator can give them to someone else.
- **Change a role** between coordinator, member and viewer.
- **Send a reset link:** a "choose a new password" email, valid for 30 minutes.

## Workspaces

A workspace groups links for one team or campaign. Coordinators make workspaces, add people (as coordinator, member
or viewer of that workspace), rename them, and archive them: an archived workspace's links keep working, but
nobody can add, change or share links in it until it's restored. A coordinator can take over a workspace that has
been left without one.

## Links

- **Make one** in a workspace: a destination (`http` or `https`), and optionally a title, tags and your own code.
  With no code you get a random 7-character one. Your own code is 4 to 40 letters, digits and hyphens;
  coordinators may go shorter. Words Snip uses itself (`links`, `health`, `auth` …) are taken.
- **Codes ignore case:** `/Spring-Sale` opens `spring-sale`. A code means one link across all of Snip.
- **Change** the destination, title or tags at any time. The very next click goes to the new place. The code never
  changes.
- **History:** every change is kept, with who made it and when.
- **Trash:** a deleted link stops working at once (visitors see a "gone" page) and can be restored for 30 days.
  After that a message waiting in RabbitMQ erases it.
- **Preview:** add a `+` to any short link (`/spring-sale+`) to see where it goes and who made it, without going.
- **QR codes** as PNG or SVG. The code holds the short link, not the destination, so a printed code keeps working
  when you change where the link goes.
- **Test the redirect:** Snip follows the link from its own server and tells you what a visitor would get. It never
  follows links into private networks.
- **Export** the list, with its filters, as CSV.

## Clicks and stats

- Each link's page shows its clicks per day, where they came from (`instagram`, a site's name, or `direct`), the
  devices, the countries, and how many unique visitors.
- Link-preview bots (WhatsApp, Slack and the like, fetching a link to draw its card) are saved but never counted.
- Countries need a proxy or CDN in front of Snip that adds a country header (`COUNTRY_HEADER`).
- Snip never keeps a visitor's IP address, only a keyed hash of it, to count unique visitors.
- A link's clicks over the last days you choose can be downloaded as CSV, in your time zone.
- **Limits:** one visitor may open 300 short links a minute, and one link may be opened 5,000 times a minute by
  everyone together. When a link hits its limit, its owner and its workspace's coordinators are told, at most once
  an hour.

## Sharing one link with a Viewer

- A coordinator (any link in their workspace) or a member (their own) can share a single link with a Viewer for a
  number of days or until a date. The Viewer must have accepted their invite first.
- The Viewer finds it under **Shared with me**, with its stats, even without being in the link's workspace.
- Sharing again moves the end date. A day before it ends, the Viewer and the person who shared it are reminded.
  After the end date the link disappears from the Viewer's list. It can be unshared at any time.

## Reports

- **Kinds:** clicks, links, or shared links; as PDF or CSV; for one workspace or all of yours, over up to 366 days,
  in your time zone.
- **In the background:** asking answers at once. The worker builds the report (queued, then running, then ready),
  and you get a notice, and an email if you ticked "Email me when it's ready". A report that keeps failing is
  marked failed.
- **Weekly:** a report can repeat every Monday at 08:00 in your time zone, until you stop it.
- **Downloads** work for 7 days, then the file is deleted. Only the person who asked can download it.
- Up to 5 reports can wait or run at once per person, and one waiting or running can be cancelled.

## Notifications

Notices show in the app; some kinds also come by email. Each person chooses, per kind, on the Notifications page.
Nobody is told about their own action.

| Notice | Who gets it | By default |
|---|---|---|
| A link is shared with me | the Viewer | in the app and by email |
| A share ends tomorrow | the Viewer, and whoever shared it | in the app |
| Someone else changes my link, or gives it to me | the link's owner | in the app |
| Someone else moves my link to Trash | the link's owner | in the app |
| A link is so busy that visitors are refused | the link's owner and its workspace's coordinators | in the app and by email |
| Someone in the company is disabled | the company's coordinators | in the app |
| An invite I sent expires soon | the admin who sent it | in the app |
| A report I asked for is ready, or couldn't be made | the person who asked | in the app (ready: email too if ticked) |
| Snip's queues need a look | the admins of the company that runs Snip | in the app and by email |

Sign-in codes and password resets are always emailed, and can't be turned off.

## Emails

Every email goes through RabbitMQ and is sent by the worker (if RabbitMQ is down, the API sends it itself). Sign-in
codes and resets go first, ahead of bulk mail. A failed send is tried again after 10 seconds, 1 minute and 10 minutes,
then marked Failed. The admin's **Email log** shows every email and how it went, and has **Retry** for one failed email
or all of them.

## The admin console

| Page | What it's for |
|---|---|
| Users | Everyone in the company and their state; invites, roles, disabling, reset links |
| Company | The company's details and how many people are active or still invited |
| Email log | Every email Snip tried to send, with Retry |
| Audit log | Who did what, and when. It can't be changed or deleted, not even by Snip itself |
| System health | Every queue, the click backlog and the warnings. Only for the admins of the company that runs Snip (`OPS_COMPANY_DOMAIN`) |

## Snip Cloud and Login with Snip

Admins and coordinators can register the company's own apps in **Snip Cloud**, so people sign in to them with
their Snip account:

- A **project** is one app: its name, the exact addresses Snip may send people back to, and the people allowed in,
  each tagged `admin` or `viewer` for that app.
- The **client secret** is shown once, when the project is made, and Snip keeps only a hash of it. A new secret
  stops the old one at once.
- People see an "Allow this app?" page the first time, and the app gets a signed ID token saying who they are.
  `xyz/` is a working example ([`getting-started.md`](getting-started.md), step 3).
- Deleting a project means its app can't sign anyone in again.
