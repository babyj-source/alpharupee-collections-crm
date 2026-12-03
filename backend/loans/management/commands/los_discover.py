from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from loans.los_mongo import LosNotConfigured, client, is_sensitive, shape, valid_path

SKIP_DBS = {"admin", "local", "config"}


class Command(BaseCommand):
    help = (
        "Read-only. Shows the shape of the LOS MongoDB: databases, collections, document counts, and field names with "
        "their types (never values). `--values FIELD --collection NAME` shows the distinct values and counts of ONE "
        "field, refused when its name looks personal (pan, aadhaar, phone, name, address, ...)."
    )

    def add_arguments(self, p):
        p.add_argument("--db", default="", help="Database name (default LOS_MONGO_DB)")
        p.add_argument("--collection", default="", help="Only this collection")
        p.add_argument("--sample", type=int, default=50, help="Documents read per collection for the field list (newest first)")
        p.add_argument("--values", default="", help="Field path whose distinct values to count (needs --collection)")
        p.add_argument("--depth", type=int, default=3, help="How many levels of nested fields to list (default 3, at most 8)")
        p.add_argument("--under", default="", help="Only list field paths that start with this prefix, for example data.alrpLoanDetails")
        p.add_argument("--limit", type=int, default=40, help="Most values shown with --values")

    def handle(self, *a, **o):
        out = self.stdout.write
        try:
            cl = client(settings.LOS_MONGO_URI)
            db_names = [d for d in cl.list_database_names() if d not in SKIP_DBS] if not (o["db"] or settings.LOS_MONGO_DB) else []
        except LosNotConfigured as exc:
            raise CommandError(f"{exc}. Set it with: bash /opt/crm/current/server-tools/set-secret.sh LOS_MONGO_URI")
        except Exception as exc:  # connection, auth, DNS, TLS: print the kind of error, never the address
            raise CommandError(f"Could not read the LOS MongoDB: {type(exc).__name__}: {str(exc)[:200]}")

        name = o["db"] or settings.LOS_MONGO_DB
        if not name:
            out("databases this user can see: " + ", ".join(db_names or ["(none)"]))
            out("Set LOS_MONGO_DB (set-secret.sh LOS_MONGO_DB) or pass --db NAME to look inside one.")
            return
        db = cl[name]

        if o["values"]:
            self._values(db, o)
            return

        colls = [o["collection"]] if o["collection"] else sorted(db.list_collection_names())
        out(f"database {name}: {len(colls)} collection(s)")
        for c in colls:
            coll = db[c]
            out(f"\n== {c}  ~{coll.estimated_document_count()} documents")
            docs = list(coll.find({}).sort("_id", -1).limit(max(1, min(o["sample"], 500))))
            for path, (n, types) in shape(docs, max(1, min(o["depth"], 8))).items():
                if o["under"] and not (path == o["under"] or path.startswith(o["under"] + ".") or path.startswith(o["under"] + "[]")):
                    continue
                out(f"   {path}  [{'/'.join(types)}]  in {n}/{len(docs)}{'  (personal-looking name)' if is_sensitive(path) else ''}")

    def _values(self, db, o):
        field, coll = o["values"], o["collection"]
        if not coll:
            raise CommandError("--values needs --collection NAME")
        if not valid_path(field):
            raise CommandError("That is not a plain field path (letters, digits, _ and . only).")
        if is_sensitive(field):
            raise CommandError(f"Refused: '{field}' looks like personal data. Pick the status or stage field instead.")
        rows = db[coll].aggregate(
            [{"$group": {"_id": f"${field}", "n": {"$sum": 1}}}, {"$sort": {"n": -1}}, {"$limit": max(1, min(o["limit"], 100))}],
            allowDiskUse=False, maxTimeMS=60000,
        )
        self.stdout.write(f"{coll}.{field}: distinct values (count)")
        for r in rows:
            self.stdout.write(f"   {r['_id']!r}: {r['n']}")
