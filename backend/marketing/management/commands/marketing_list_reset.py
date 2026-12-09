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
PASSES = 8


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
        self.stdout.write(f"{campaign}: {len(leads)} entries in the Smartflo list (read in {pages} page(s)); "
                          f"{len(mine)} are customers this CRM holds, {len(leads) - len(mine)} are not in this CRM")
        if not complete:
            self.stdout.write("  NOTE: the list may hold more than this: Smartflo gave no further page. Run it again after this to take out what is left.")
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
        """Take every lead out of the list: in chunks by lead id, one by one if Smartflo refuses a chunk. Reads the list again until it is empty."""
        removed = 0
        for n in range(PASSES):
            ids = [x["lead_id"] for x in leads]
            if not ids:
                break
            for i in range(0, len(ids), CHUNK):
                chunk = ids[i:i + CHUNK]
                try:
                    client.delete_leads(list_id, "lead_id", chunk)
                    removed += len(chunk)
                except SmartfloError:
                    for lid in chunk:
                        try:
                            client.delete_lead(lid)
                            removed += 1
                        except SmartfloError as exc:
                            self.stdout.write(f"  stopped: {str(exc)[:120]}")
                            return removed
                        sleep(0.25)
                sleep(0.3)
            try:
                leads, _p, _c = read_list(client, list_id)
            except SmartfloError:
                break
        return removed
