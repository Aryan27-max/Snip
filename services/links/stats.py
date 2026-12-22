"""Click stats and CSV files (PRD v1.1 FR-L6 "clicks over time, top referrers, devices, countries";
GET /links/{id}/stats; "See click stats / export CSV": coordinators, members, viewers).

Everything here reads through the request's database session, so row-level security has already decided
which clicks exist for the caller: the clicks of links they can see (migration 0014), which includes a link
shared with them until the share ends (0015).

Counts leave out link-preview bots (is_bot, PRD FR-R7). "Unique visitors" counts distinct ip_hash values: the
same address on the same server secret gives the same hash (services/links/clicks.py), so it's people-ish, not exact
(a family behind one router counts once; a phone moving between Wi-Fi and 4G counts twice).

Days are counted in the viewer's time zone (the browser sends it, e.g. Asia/Kolkata), so "today" on the chart
is their today.
"""

import csv
import io
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi.responses import Response
from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Click
from middleware.errors import AppError

TOP = 10  # rows in each "top" list
CSV_MAX_ROWS = 100_000  # one file; more than that, pick fewer days


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise AppError(400, "BAD_TIME_ZONE", "Unknown time zone. Use a name like Asia/Kolkata or UTC.") from None


def period(days: int, tz: ZoneInfo) -> tuple[date, datetime]:
    """The first day shown (today counts as one of the days) and the moment it starts, in that time zone."""
    first = datetime.now(tz).date() - timedelta(days=days - 1)
    return first, datetime.combine(first, time(), tzinfo=tz)


async def link_stats(db: AsyncSession, link_id: int, days: int, tz_name: str) -> dict:
    tz = zone(tz_name)
    first, since = period(days, tz)
    mine = (Click.link_id == link_id) & (Click.at >= since)
    human = mine & Click.is_bot.is_(False)

    clicks, visitors, bots = (await db.execute(
        select(func.count().filter(Click.is_bot.is_(False)),
               func.count(distinct(Click.ip_hash)).filter(Click.is_bot.is_(False)),
               func.count().filter(Click.is_bot.is_(True))).where(mine)
    )).one()

    day = func.date(func.timezone(tz.key, Click.at))  # the click's date where the viewer is
    by_day = dict((await db.execute(select(day, func.count()).where(human).group_by(day))).all())
    per_day = [{"day": (first + timedelta(days=i)).isoformat(), "clicks": by_day.get(first + timedelta(days=i), 0)}
               for i in range(days)]  # every day, with 0 for quiet ones

    async def top(column) -> list[dict]:
        rows = await db.execute(
            select(column, func.count()).where(human).group_by(column).order_by(func.count().desc(), column).limit(TOP)
        )
        return [{"name": name or "Unknown", "clicks": n} for name, n in rows.all()]

    sources = await top(Click.referrer)
    return {
        "days": days,
        "time_zone": tz.key,
        "from": first.isoformat(),
        "clicks": clicks,
        "unique_visitors": visitors,
        "bots": bots,  # previews by WhatsApp, Slack … not in the counts above
        "top_source": sources[0]["name"] if sources else None,
        "per_day": per_day,
        "sources": sources,
        "devices": await top(Click.device),
        "countries": await top(Click.country),
    }


async def link_clicks(db: AsyncSession, link_id: int, days: int, tz_name: str) -> list[tuple]:
    """Each click (people only), newest first, for the CSV. Never the IP hash: a file travels further."""
    tz = zone(tz_name)
    _first, since = period(days, tz)
    rows = (await db.execute(
        select(Click.at, Click.referrer, Click.device, Click.country)
        .where((Click.link_id == link_id) & (Click.at >= since) & Click.is_bot.is_(False))
        .order_by(Click.at.desc(), Click.id.desc()).limit(CSV_MAX_ROWS + 1)
    )).all()
    if len(rows) > CSV_MAX_ROWS:
        raise AppError(422, "TOO_MANY_CLICKS", f"More than {CSV_MAX_ROWS:,} clicks in that period. Pick fewer days.")
    return [(at.astimezone(tz).isoformat(timespec="seconds"), source, device, country or "") for at, source, device, country in rows]


async def clicks_since(db: AsyncSession, link_ids: list[int], days: int = 30) -> dict[int, int]:
    """Clicks in the last `days` days (people only) for several links at once: the lists' "Clicks · 30d"."""
    if not link_ids:
        return {}
    since = datetime.now(ZoneInfo("UTC")) - timedelta(days=days)
    rows = await db.execute(
        select(Click.link_id, func.count())
        .where(Click.link_id.in_(link_ids) & (Click.at >= since) & Click.is_bot.is_(False))
        .group_by(Click.link_id)
    )
    return dict(rows.all())


# ---------- CSV ----------


def cell(value) -> str:
    """A spreadsheet runs a cell that starts with = + - @ as a formula (CSV injection): a title like
    "=HYPERLINK(...)" could do harm on a viewer's computer. Such cells get a leading ' so they stay text."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def csv_file(filename: str, header: list[str], rows: list) -> Response:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows([cell(v) for v in row] for row in rows)
    return Response(
        "﻿" + out.getvalue(),  # the BOM makes Excel read it as UTF-8 (names like "Léa", "₹")
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )
