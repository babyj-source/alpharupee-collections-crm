"""Empty a Marketing campaign's Smartflo lead list and send the campaign's current customers again, as new.

Use it when the list holds customers that do not belong to this CRM (for example a list shared with another environment), so the agents' calls
connect to customers the CRM cannot show. Nothing in the CRM is deleted: only the entries of the Smartflo lead list, and today's "sent" marks of
this campaign (so the customers in the CRM's pool are sent again; the button "Put new customers in the list" would skip them as already sent).

    manage.py marketing_list_reset approved                # only counts, changes nothing
    manage.py marketing_list_reset approved --clear        # empty the list, forget today's sends, send the pool again
    manage.py marketing_list_reset approved --clear --no-push

Campaign keys: approved, application, missed, repeat, callback. Prints counts only, never phone numbers."""
from time import sleep

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from dialer import views as dv
from dialer.lists import read_list
from dialer.models import DialerSession
from dialer.smartflo import SmartfloError
from marketing import services
from marketing.models import LeadPush, LosLead

CHUNK = 100
PASSES = 150           # x 100 entries: enough for a list of 15,000
SETTLE_TRIES = 12      # Smartflo can go on showing entries it has just deleted: wait up to 12 x 5 s before believing the list is empty
SETTLE_SECONDS = 5


class Command(BaseCommand):
    help = "Count (default) or empty (--clear) a Marketing campaign's Smartflo lead list, then send the campaign's current customers again."

    def add_arguments(self, p):
        p.add_argument("campaign", help="approved, application, missed, repeat or callback")
        p.add_argument("--clear", action="store_true", help="really empty the list (without it nothing is changed)")
        p.add_argument("--no-push", action="store_true", help="with --clear: do not send the customers again afterwards")
        p.add_argument("--force", action="store_true", help="with --clear: go on even if agents are signed in to the campaign")

    def handle(self, *a, campaign, clear, no_push, force, **o):
        if campaign not in services.CAMPAIGNS:
            raise CommandError("Unknown campaign. Use one of: " + ", ".join(services.CAMPAIGNS))
        if not dv.enabled():
            raise CommandError("Smartflo is switched off on this server, or no token is set.")
        camp = services.campaign(campaign)
        if not camp.configured:
            raise CommandError("The campaign has no Smartflo campaign id and list id yet.")
        client = dv.get_client()
        try:
            leads, pages, complete = read_list(client, camp.smartflo_list_id)
        except SmartfloError as exc:
            raise CommandError(f"Could not read the Smartflo list: {str(exc)[:150]}")
        ours = set(LosLead.objects.filter(application_id__in={x["account"] for x in leads}).values_list("application_id", flat=True))
        mine = [x for x in leads if x["account"] in ours]
        shown = f"at least {len(leads)}" if (not complete or len(leads) >= 100) else str(len(leads))
        self.stdout.write(f"{campaign}: {shown} entries in the Smartflo list (read in {pages} page(s)); "
                          f"{len(mine)} are customers this CRM holds, {len(leads) - len(mine)} are not in this CRM")
        if not complete:
            self.stdout.write("  NOTE: Smartflo gives 100 entries at a time, so the list may hold more than this. --clear keeps going until it is empty.")
        active = DialerSession.objects.filter(campaign=camp, ended_at__isnull=True, token_expires_at__gt=timezone.now()).count()
        if active:
            self.stdout.write(f"  {active} agent(s) are signed in to this campaign.")
        if not clear:
            self.stdout.write("Nothing was changed. Run again with --clear to empty the list and send the current customers again.")
            return
        if active and not force:
            raise CommandError("Agents are signed in to this campaign. Ask them to press Stop first, or run again with --force.")
        removed = self.empty(client, camp.smartflo_list_id, leads)
        self.stdout.write(f"removed {removed} entries from the Smartflo list")
        forgot = LeadPush.objects.filter(campaign=camp, pushed_on=timezone.localdate()).delete()[0]
        self.stdout.write(f"forgot {forgot} of today's sends, so the current customers count as new")
        if no_push:
            self.stdout.write("Not sending (--no-push). Press 'Put new customers in the list' on the Marketing screen when ready.")
            return
        sent, total, error = services.push_pool(campaign, client)
        self.stdout.write(f"sent {sent} of {total} customers to the Smartflo list" + (f"; stopped on an error: {error}" if error else ""))

    def empty(self, client, list_id, leads):
        """Take every lead out of the list: in chunks by lead id (one by one if Smartflo refuses a chunk). Smartflo goes on showing entries for a
        while after it has deleted them, and answers a second delete of them with 'Invalid or Deleted Data', so what was deleted is remembered
        and the list is read again, after a wait, until nothing is left that was not already deleted."""
        gone, removed = set(), 0
        for _ in range(PASSES):
            ids = [x["lead_id"] for x in leads if x["lead_id"] not in gone]
            if not ids:
                break
            for i in range(0, len(ids), CHUNK):
                chunk = ids[i:i + CHUNK]
                try:
                    client.delete_leads(list_id, "lead_id", chunk)
                    removed += len(chunk)
                    gone.update(chunk)
                except SmartfloError as exc:
                    if _already_gone(exc):
                        gone.update(chunk)
                        continue
                    for lid in chunk:
                        try:
                            client.delete_lead(lid)
                            removed += 1
                        except SmartfloError as exc2:
                            if not _already_gone(exc2):
                                self.stdout.write(f"  stopped: {str(exc2)[:120]}")
                                return removed
                        gone.add(lid)
                        sleep(0.25)
                sleep(0.3)
            leads = self.fresh(client, list_id, gone)
            if leads is None:
                self.stdout.write("  stopped: Smartflo still shows entries it has deleted. Wait a minute and run it again.")
                break
        return removed

    def fresh(self, client, list_id, gone):
        """The list as Smartflo shows it now, without what was deleted. Waits while it only shows entries that were just deleted; None if it still does after the wait."""
        for _ in range(SETTLE_TRIES):
            try:
                leads, _p, _c = read_list(client, list_id)
            except SmartfloError:
                return []
            left = [x for x in leads if x["lead_id"] not in gone]
            if left or not leads:
                return left
            sleep(SETTLE_SECONDS)
        return None


def _already_gone(exc):
    t = str(exc).lower()
    return "invalid or deleted" in t or "could not be found" in t or "not found" in t
