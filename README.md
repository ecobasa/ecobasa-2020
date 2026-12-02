# Ecobasa Redesign 2020
Ecobasa is a gift-economy network for sustainable communities

This is a work-in-progress attempt of a redesign.

What people and communities do on ecobasa:
- **Give and wish for things**: materials, tools, anything else, matched nearby.
- **Share skills**: teach, learn by doing, lend a hand; volunteer at communities and help
  with their projects.
- **Swap seeds & plants**: seeds and plants are their own kind, with variety, harvest year and whether they are
  open-pollinated, matched by crop; a community can keep a seed library.
- **Share food**: a harvest too big to eat, preserves and food saved from the bin, with an
  optional best-before date.
- **Run a tool library**: lend tools instead of giving them away. People ask for the days
  or hours they need something, and a lending calendar shows who has what when.
- **Share cars in a community**: the community's cargo bike, car, trailer or van (their
  own kind, "Vehicle"), booked by the day or the hour, like the tools.


## Setup with Docker

The simplest way to develop: Docker brings PostGIS, GDAL and Mailpit along.

```
cp django.env.example django.env
cp postgres.env.example postgres.env
docker compose up
```

In `postgres.env`, set the user, password and database that `DATABASE_URL` in `django.env`
uses (`ecobasa`/`ecobasa`/`ecobasa` in the example).

- `django`: compiles translations, migrates and runs the dev server on http://localhost:8000
- `database`: PostGIS
- `mailpit`: catches all emails, at http://localhost:8025
- `watch`: rebuilds the CSS on changes
- `scheduler`: the [scheduled jobs](#scheduled-jobs), only with `docker compose --profile scheduler up`
- `stripe`: forwards Stripe's test-mode webhooks to `django`, only with `docker compose --profile stripe up`

Commands and tests run in the `django` container:
```
docker compose exec django python manage.py createsuperuser
docker compose exec django python manage.py seed_demo_data
docker compose exec django pytest
```

After changing `Pipfile`, rebuild the image: `docker compose build django`.

## Setup without Docker

### Postgis
Because we are using postgis for location fields,
you need a postgres db with postgis extensions for this to work, even for development, sorry.

Install postgresql database server and postgis dependencies:
```
apt install libgdal-dev postgis postgresql-12
```

Create normal database in postgres:
```
su postgres
createuser ecobasa
createdb ecobasa -O ecobasa
```

Then add postgis extensions to this database:
```
su postgres
psql -d ecobasa
CREATE EXTENSION postgis;
```

### normal dev setup
```
pipenv install --dev
pipenv shell
python manage.py migrate
npm install
npm run build
```

## Run Tests

The database user must have permission to create a new test database and add postgis extensions:
```
su postgres
psql
ALTER_ROLE ecobasa SUPERUSER;
```

```
pytest
```

The check of every vocabulary name is slow and left out; CI runs it. To run it too:
`pytest -m ""`.

## Production

On the server:

```
cp django.env.example django.env
cp postgres.env.example postgres.env
echo "COMPOSE_FILE=docker-compose.production.yaml:docker-compose.server.yaml" > .env
docker compose up -d --build
```

How requests reach `nginx` depends on the server, so it goes into `docker-compose.server.yaml`
there (not in the repo): a published port for a proxy on the host, or the network and labels
of a proxy running in Docker. For example:

```
services:
  nginx:
    ports:
      - "127.0.0.1:8000:80"
```

In `django.env`: `DJANGO_SETTINGS_MODULE=settings.production`, `DJANGO_SECRET_KEY`,
`DATABASE_URL` (host `database`), `DJANGO_SITE_URL=https://ecobasa.org` and the
`DJANGO_EMAIL_*` of the mail server (see `settings/production.py`).

- `database`: PostGIS, its data in `./postgres-data`
- `django`: migrates, collects the static files into `./static-collected` and runs gunicorn
  (`GUNICORN_CMD_ARGS`, by default 3 workers with 4 threads each); uploads are in `./media`
- `scheduler`: the [scheduled jobs](#scheduled-jobs)
- `nginx`: serves `static-collected` and `media`, passes the rest to `django`

The image contains the code, the built CSS and the compiled translations. To update:
`git pull`, then `docker compose up -d --build`.

## Management commands

add `docker compose exec django` before the following commands for a docker setup

- `python manage.py load_vocabularies`: loads the thing vocabularies
  (`gift_economy/gifts/vocabularies/`) after editing them and recognizes existing listings again.
- `python manage.py match_everything`: matches all existing offers and wishes, e.g. after
  changing the matching.
- `python manage.py send_test_reply "text" [--key KEY] [--photo path]`: in development, answers
  the latest (or a given) reference request in Mailpit like a mail app would; then run
  `fetch_reference_replies`.

## Settings (env)

- `STADIA_MAPS_KEY`: for the map tiles
- `DJANGO_ADMINS` (`error@ecobasa.org`): who gets an email about every server error, comma
  separated; production only
- `DJANGO_SITE_URL`: base for links in emails, e.g. `https://ecobasa.org`
- `JITSI_BASE_URL` (`https://meet.systemli.org`): the Jitsi server for online gift-circles.
  `JITSI_EMBED` (true): show the room inside ecobasa's page; only for servers that allow
  ecobasa to embed them (their `Content-Security-Policy: frame-ancestors`), otherwise the
  page links to the room
- `REFERENCE_REPLY_ADDRESS`: e.g. `references@ecobasa.org`. Replies go to
  `references+<key>@ecobasa.org`; the key is also in the subject, in case the mail server
  doesn't deliver plus addresses. Leave empty to only offer the link.
- `REFERENCE_IMAP_HOST` (e.g. `mail.ecobytes.net`), `REFERENCE_IMAP_USER`,
  `REFERENCE_IMAP_PASSWORD`, `REFERENCE_IMAP_FOLDER` (default `INBOX`): the mailbox for replies.
  In development, replies are read from Mailpit instead of IMAP.
- `REFERENCE_REQUEST_DELAY_DAYS` (1), `REFERENCE_REQUEST_UNDATED_DELAY_DAYS` (7),
  `REFERENCE_REQUEST_MAX_AGE_DAYS` (30): when to ask for a reference, and how far back
- `EVENT_STALE_DAYS` (60), `EVENT_ARCHIVE_GRACE_DAYS` (14): when an ongoing event (no end
  date) nobody updated gets an "Is this still current?" email, and when it is archived
  without an answer. Events with an end date are archived once it has passed
- `TOUR_ARCHIVE_AFTER_DAYS` (7): how many days after its last day a tour is archived
- `TOUR_IDEA_STALE_DAYS` (180), `TOUR_IDEA_ARCHIVE_GRACE_DAYS` (14): the same as for events,
  for a tour idea (a tour without days yet)
- `ASSOCIATION_NAME` (ecobasa), `ASSOCIATION_ADDRESS`: the association behind ecobasa, on the
  privacy page, in the supporters' welcome email and on donation receipts; address lines
  separated by `|`
- `ASSOCIATION_BOARD`, `ASSOCIATION_REGISTER`, `ASSOCIATION_PHONE`, `ASSOCIATION_VAT_ID`,
  `ASSOCIATION_RESPONSIBLE`: for the imprint, each left out while empty: who represents the
  association, its register entry (court and number), a phone number, its VAT ID (only if it
  has one), and who is responsible for the content (name and address, lines separated by `|`)
- `SUPPORTERS_EMAIL` (`DJANGO_CONTACT_EMAIL`): where the board's notices about new supporters go
- `SUPPORTERS_IBAN`, `SUPPORTERS_BIC`, `SUPPORTERS_BANK`: the account for standing orders; until
  it is set, supporters are told the details follow
- `STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`, `STRIPE_WEBHOOK_SECRET`: online payments by card or SEPA direct debit
  through Stripe; without a key only the standing order is offered. The webhook endpoint is
  `/support/stripe/webhook/` with the events `checkout.session.completed`,
  `checkout.session.async_payment_succeeded`, `invoice.paid` and `customer.subscription.deleted`.
  Locally: `docker compose --profile stripe up` forwards them; the signing secret it prints
  goes into `STRIPE_WEBHOOK_SECRET`
- `SUPPORTERS_DEDUCTIBLE_FROM` (2027): until the tax office's notice is set, contributions are
  "expected to be tax-deductible from" this year
- `SUPPORTERS_TAX_NOTICE` (`60a` or `exemption`), `SUPPORTERS_TAX_NOTICE_DATE` (YYYY-MM-DD),
  `SUPPORTERS_TAX_PERIOD` (for `exemption`), `SUPPORTERS_TAX_OFFICE`, `SUPPORTERS_TAX_NUMBER`,
  `SUPPORTERS_PURPOSES` (as they follow "Förderung"): for donation receipts, which only go out
  once all of these and `ASSOCIATION_ADDRESS` are set
- `SUPPORTERS_SIGNER`: optional, printed under receipts as who signs for the board

## Scheduled jobs

The jobs that run on their own are in [`crontab`](crontab), run by
[supercronic](https://github.com/aptible/supercronic) in the `scheduler` container (same image
and settings as `django`, times in `TZ`, Europe/Berlin). It logs to the container output, and
skips a job while its previous run is still going.

| When | Command |
| --- | --- |
| every 5 minutes | `fetch_reference_replies` |
| every 5 minutes | `send_video_call_links` |
| daily, 9:00 | `archive_stale_events` |
| daily, 9:00 | `send_gift_circle_reminders` |
| daily, 9:05 | `archive_stale_tours` |
| daily, 9:10 | `send_gift_circle_results` |
| daily, 9:20 | `ask_if_wishes_came_true` |
| daily, 10:00 | `send_reference_requests` |
| Thursdays, 17:00 | `send_suggestion_emails` |
| January 15, 10:00 | `send_donation_receipts` (only once `SUPPORTERS_TAX_*` is set) |

To change a time or add a job, edit `crontab` and restart the container
(`docker compose restart scheduler`). Any job can still be run by hand with
`python manage.py <command>`.

In development the scheduler is off, so emails only go out when you run a command. To try it
(emails land in Mailpit):
```
docker compose --profile scheduler up
```
