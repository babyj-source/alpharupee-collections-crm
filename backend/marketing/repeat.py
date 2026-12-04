"""Repeat (closed loan): customers whose previous loan was closed in the LMS in the last 7 days, and who now hold no active loan.

Day 1 is the closure day; the customer is rung on day 2 and day 5 and invited to apply again (there is no pre-approved offer: the new application
goes through the rules engine like any other). Read-only against the LMS. Only a name, a mobile and the closure date are kept (as a LosLead).
Not yet known to the CRM, so not applied here: a Risk block on the customer, a do-not-contact flag and an open complaint."""
from collections import Counter
from datetime import date, datetime, timedelta

from django.utils import timezone

from loans.lms import LmsReader
from loans.phones import normalise_mobile
from loans.sync import _full_name

from .los import active_loan_mobiles
from .models import LosLead

WINDOW_DAYS = 7                      # day 1 (closure day) to day 7


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def sync(reader=None, now=None, dry_run=False):
    """Bring the Repeat list in line with the LMS. Returns counts only: {"closed", "eligible", "skipped": {why: n}, "left": n}."""
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    reader = reader or LmsReader()
    latest = {}
    for r in reader.closed_since(today - timedelta(days=WINDOW_DAYS - 1)):
        closed = _date(r.get("closed_on_value_date"))
        if closed is None or closed > today:
            continue
        cid = str(r["customer_id"])
        old = latest.get(cid)
        if old is None or (closed, -(int(r.get("holder_num") or 0))) > (old["_closed"], -(int(old.get("holder_num") or 0))):
            latest[cid] = {**r, "_closed": closed}
    active = {str(c) for c in reader.active_customer_ids()}
    skipped = Counter()
    wanted = {cid: r for cid, r in latest.items() if cid not in active}
    skipped["active_loan"] += len(latest) - len(wanted)
    phones = reader.phones(list(wanted)) if wanted else {}
    holders = active_loan_mobiles() if wanted else set()
    rows = {}
    for cid, r in wanted.items():
        p1, p2 = phones.get(cid, (None, None))
        mobile = normalise_mobile(p1) or normalise_mobile(p2)
        if not mobile:
            skipped["no_mobile"] += 1
            continue
        if mobile in holders:
            skipped["active_loan"] += 1
            continue
        app_id = f"RP{r['account_id']}"[:40]
        rows[app_id] = dict(application_id=app_id, campaign="repeat", reason="repeat", name=_full_name(r).title()[:120], mobile=mobile, stage="CLOSED",
                            status="Closed", last_activity=timezone.make_aware(datetime.combine(r["_closed"], datetime.min.time())), in_pool=True)
    own = LosLead.objects.filter(campaign="repeat", in_pool=True)
    left = own.exclude(application_id__in=list(rows)).count()
    if not dry_run:
        LosLead.objects.bulk_create([LosLead(**v) for v in rows.values()], update_conflicts=True, unique_fields=["application_id"],
                                    update_fields=["campaign", "reason", "name", "mobile", "stage", "status", "last_activity", "in_pool"])
        own.exclude(application_id__in=list(rows)).update(in_pool=False)
    return {"closed": len(latest), "eligible": len(rows), "skipped": dict(skipped), "left": left}
