# SPDX-License-Identifier: Apache-2.0
"""Seed one client database from its config. Runs inside ``odoo shell``.

The host wrapper puts CONFIG (dict) and OPTIONS (dict) in front of this file.

Dry run is the default: it only reads and prints, per field, whether it would
FILL an empty value or SKIP because a value already exists. Nothing is written
and the transaction is rolled back.

Apply mode (OPTIONS["apply"]) writes only the FILL items, never overwrites an
existing value, never sends mail, and commits only when OPTIONS["commit"] is
true. Apply mode is for a new or approved database; live seeding needs the
owner's go-ahead and a verified backup first.
"""

import base64
import hashlib
import json

CONFIG = globals().get("CONFIG") or {}
OPTIONS = globals().get("OPTIONS") or {}
APPLY = bool(OPTIONS.get("apply"))
COMMIT = bool(OPTIONS.get("commit"))

MAIL_SAFE = dict(
    no_reset_password=True,
    mail_create_nosubscribe=True,
    mail_create_nolog=True,
    mail_notrack=True,
    tracking_disable=True,
    mail_auto_subscribe_no_notify=True,
    mail_notify_force_send=False,
)

# Values Odoo puts in a fresh database. They count as empty, so seeding may fill them.
PLACEHOLDER_COMPANY_NAMES = {"", "my company", "yourcompany", "your company"}
PLACEHOLDER_TIMEZONES = {"", "utc"}

PLAN = []


def note(area, field, action, current="", wanted="", reason=""):
    PLAN.append(
        {
            "area": area,
            "field": field,
            "action": action,
            "current": current,
            "wanted": wanted,
            "reason": reason,
        }
    )


def text(value):
    if value is None or value is False:
        return ""
    return str(value).strip()


def cfg(path, default=""):
    node = CONFIG
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return default if node is None else node


def asset(path):
    return (CONFIG.get("_assets") or {}).get(path)


def short(value):
    value = text(value).replace("\n", " ")
    return value if len(value) <= 70 else value[:69] + "…"


def image_sha1(value):
    if not value:
        return ""
    try:
        return hashlib.sha1(base64.b64decode(value)).hexdigest()
    except Exception:
        return "unreadable"


def same_url(a, b):
    def norm(u):
        u = text(u).lower()
        for prefix in ("https://", "http://"):
            if u.startswith(prefix):
                u = u[len(prefix):]
        if u.startswith("www."):
            u = u[4:]
        return u.rstrip("/")

    return bool(norm(a)) and norm(a) == norm(b)


def plan_text(area, field, current, wanted, placeholders=frozenset()):
    """Decide FILL / SKIP / OK / NO_VALUE for one text field. Returns True when it should be filled."""
    wanted = text(wanted)
    current = text(current)
    if not wanted:
        note(area, field, "NO_VALUE", short(current), "", "not set in the config")
        return False
    if not current or current.lower() in placeholders:
        note(area, field, "FILL", short(current) or "(empty)", short(wanted),
             "empty" if not current else "Odoo default placeholder")
        return True
    if current.lower() == wanted.lower():
        note(area, field, "OK", short(current), short(wanted), "already the standard value")
        return False
    note(area, field, "SKIP", short(current), short(wanted), "a value already exists; never overwritten")
    return False


def stored_image(model, res_id, field):
    """Return (file_size, checksum) of a stored image from ir_attachment.

    Reading the binary field itself is not reliable across Odoo builds (some
    return an attachment object instead of base64), so the attachment row is used.
    """
    cr.execute(
        "SELECT COALESCE(file_size, 0), COALESCE(checksum, '') FROM ir_attachment "
        "WHERE res_model = %s AND res_id = %s AND res_field = %s ORDER BY id DESC LIMIT 1",
        (model, res_id, field),
    )
    row = cr.fetchone()
    return (row[0], row[1]) if row else (0, "")


E = env(su=True, context=dict(env.context, **MAIL_SAFE))  # noqa: F821
cr = E.cr
if not APPLY:
    cr.execute("SET TRANSACTION READ ONLY")
cr.execute("SHOW transaction_read_only")
readonly = cr.fetchone()[0]
if not APPLY and readonly != "on":
    raise RuntimeError("ABORT: dry run could not switch the transaction to read-only")

db_name = cr.dbname
expected_db = text(cfg("client.database"))
if expected_db and expected_db != db_name:
    raise RuntimeError("ABORT: config is for database %r but this is %r" % (expected_db, db_name))

mail_before = E["mail.mail"].sudo().search_count([]) if "mail.mail" in E else 0

company = E["res.company"].search([], order="id", limit=1)
partner = company.partner_id
company_fields = company._fields
partner_fields = partner._fields

# ---------------------------------------------------------------- company record
writes_company = {}
writes_partner = {}

legal = text(cfg("company.legal_name"))
if plan_text("company", "name (legal name)", company.name, legal, PLACEHOLDER_COMPANY_NAMES):
    writes_company["name"] = legal

logo_asset = asset("company.logo")
if not logo_asset:
    note("company", "logo", "NO_VALUE", "", "", "no logo file in the config")
elif company.uses_default_logo or not company.logo:
    note("company", "logo", "FILL", "Odoo default logo" if company.uses_default_logo else "(empty)",
         "%s (%s bytes)" % (logo_asset["file"], logo_asset["bytes"]), "default logo counts as empty")
    writes_company["logo"] = logo_asset["data"]
else:
    _, current_sha = stored_image("res.company", company.id, "logo")
    if not current_sha:
        _, current_sha = stored_image("res.partner", partner.id, "image_1920")
    if current_sha == logo_asset["sha1"]:
        note("company", "logo", "OK", "custom logo, same file as the config", logo_asset["file"],
             "already the standard logo")
    else:
        note("company", "logo", "SKIP", "custom logo already set (sha1 %s)" % current_sha[:12],
             logo_asset["file"], "a logo already exists; never overwritten")

for field, path in (
    ("street", "company.street"),
    ("street2", "company.street2"),
    ("city", "company.city"),
    ("zip", "company.zip"),
    ("phone", "company.phone"),
    ("email", "company.email"),
    ("website", "company.website"),
):
    if field not in partner_fields:
        note("company", field, "N/A", "", text(cfg(path)), "field not on this database")
        continue
    current = partner[field]
    if field == "website" and text(cfg(path)) and text(current) and same_url(current, cfg(path)):
        note("company", field, "OK", short(current), short(cfg(path)), "same website")
        continue
    if plan_text("company", field, current, cfg(path)):
        writes_partner[field] = text(cfg(path))

for field, path, model, label in (
    ("state_id", "company.state", "res.country.state", "state"),
    ("country_id", "company.country", "res.country", "country"),
):
    wanted = text(cfg(path)).upper()
    current = partner[field]
    if not wanted:
        note("company", label, "NO_VALUE", current.code if current else "", "", "not set in the config")
        continue
    domain = [("code", "=", wanted)]
    if field == "state_id":
        country_code = text(cfg("company.country")).upper() or (partner.country_id.code or "")
        if country_code:
            domain.append(("country_id.code", "=", country_code))
    record = E[model].search(domain, limit=1)
    if not record:
        note("company", label, "ERROR", current.code if current else "", wanted, "code not found")
        continue
    if not current:
        note("company", label, "FILL", "(empty)", wanted, "empty")
        writes_partner[field] = record.id
    elif current.id == record.id:
        note("company", label, "OK", current.code, wanted, "already the standard value")
    else:
        note("company", label, "SKIP", current.code, wanted, "a value already exists; never overwritten")

wanted_tz = text(cfg("company.timezone"))
if "tz" in company_fields:
    if plan_text("company", "timezone", company.tz, wanted_tz, PLACEHOLDER_TIMEZONES):
        writes_company["tz"] = wanted_tz
else:
    note("company", "timezone", "N/A", "", wanted_tz,
         "company has no timezone field on this version; users carry their own")

wanted_currency = text(cfg("company.currency")).upper()
if wanted_currency:
    currency = E["res.currency"].with_context(active_test=False).search([("name", "=", wanted_currency)], limit=1)
    if not currency:
        note("company", "currency", "ERROR", company.currency_id.name, wanted_currency, "currency not found")
    elif company.currency_id.id == currency.id:
        note("company", "currency", "OK", company.currency_id.name, wanted_currency, "already the standard value")
        if not currency.active and APPLY:
            currency.active = True
            note("company", "currency active", "FILL", "inactive", "active", "activate the standard currency")
    elif not company.currency_id:
        note("company", "currency", "FILL", "(empty)", wanted_currency, "empty")
        writes_company["currency_id"] = currency.id
    else:
        note("company", "currency", "SKIP", company.currency_id.name, wanted_currency,
             "a different currency is set; changing it needs a manual decision")

wanted_date = text(cfg("company.date_format"))
lang = E["res.lang"].with_context(active_test=False).search([("code", "=", "en_US")], limit=1)
if lang and wanted_date:
    if lang.date_format == wanted_date:
        note("company", "date format (en_US)", "OK", lang.date_format, wanted_date, "already the standard value")
    else:
        note("company", "date format (en_US)", "SKIP", lang.date_format, wanted_date,
             "a different format is set; never overwritten")

# ---------------------------------------------------------------- sign-in page branding
brand_fields = [f for f in company_fields if f.startswith("entra_login_")]
display = text(cfg("signin.display_name")) or text(cfg("company.display_name"))
if not brand_fields:
    note("signin", "branding fields", "PENDING", "", "",
         "erpforge_entra_sso on this database has no sign-in branding fields yet")
    pending = (
        ("entra_login_display_name", display),
        ("entra_login_description", cfg("signin.description")),
        ("entra_login_homepage_url", cfg("signin.homepage") or "falls back to company website"),
        ("entra_login_support_contact", cfg("signin.support_contact") or "empty: module default support contact"),
        ("entra_login_brand_color", cfg("signin.brand_color")),
        ("welcome headline", cfg("signin.welcome_headline") or "empty: Welcome to {display name}"),
        ("entra_login_logo", "separate logo" if asset("signin.logo") else "falls back to company logo"),
    )
    for field, wanted in pending:
        note("signin", field, "PENDING", "", short(wanted), "field not installed yet")
else:
    if plan_text("signin", "entra_login_display_name", company.entra_login_display_name, display):
        writes_company["entra_login_display_name"] = display
    for field, path in (
        ("entra_login_description", "signin.description"),
        ("entra_login_brand_color", "signin.brand_color"),
    ):
        if plan_text("signin", field, company[field], cfg(path)):
            writes_company[field] = text(cfg(path))
    support = text(cfg("signin.support_contact"))
    if not support:
        note("signin", "entra_login_support_contact", "FALLBACK", short(company.entra_login_support_contact), "",
             "left empty; the error page uses the module default support contact")
    elif plan_text("signin", "entra_login_support_contact", company.entra_login_support_contact, support):
        writes_company["entra_login_support_contact"] = support
    headline = text(cfg("signin.welcome_headline"))
    headline_fields = [f for f in brand_fields if "welcome" in f or "headline" in f]
    if not headline_fields:
        note("signin", "welcome headline", "PENDING", "", headline or "empty: Welcome to {display name}",
             "this erpforge_entra_sso version has no welcome headline field")
    else:
        hf = headline_fields[0]
        if not headline:
            note("signin", hf, "FALLBACK", short(company[hf]), "",
                 "left empty; the page shows Welcome to {display name}")
        elif plan_text("signin", hf, company[hf], headline):
            writes_company[hf] = headline
    homepage = text(cfg("signin.homepage"))
    website_after = writes_partner.get("website") or partner.website
    if not homepage:
        note("signin", "entra_login_homepage_url", "FALLBACK", short(company.entra_login_homepage_url), "",
             "not set; the page uses the company website")
    elif not text(company.entra_login_homepage_url) and same_url(homepage, website_after):
        note("signin", "entra_login_homepage_url", "FALLBACK", "(empty)", short(homepage),
             "same as the company website; left empty so the page uses the company website")
    elif plan_text("signin", "entra_login_homepage_url", company.entra_login_homepage_url, homepage):
        writes_company["entra_login_homepage_url"] = homepage
    signin_logo = asset("signin.logo")
    if not signin_logo:
        note("signin", "entra_login_logo", "FALLBACK", "set" if company.entra_login_logo else "(empty)", "",
             "no separate sign-in logo; the page uses the company logo")
    elif not company.entra_login_logo:
        note("signin", "entra_login_logo", "FILL", "(empty)", signin_logo["file"], "empty")
        writes_company["entra_login_logo"] = signin_logo["data"]
    else:
        note("signin", "entra_login_logo", "SKIP", "already set", signin_logo["file"], "never overwritten")

# ---------------------------------------------------------------- admin user (owner)
login = text(cfg("admin_user.login"))
users = E["res.users"].with_context(active_test=False).search([("login", "=ilike", login)])
writes_user_partner = {}
if not users:
    note("admin_user", "user", "MISSING", "", login, "no user with this login; create it during provisioning")
elif len(users) > 1:
    note("admin_user", "user", "ERROR", str(users.ids), login, "more than one user has this login")
else:
    user = users[0]
    up = user.partner_id
    if not user.active:
        note("admin_user", "active", "SKIP", "archived", "active", "archived user is not changed by seeding")
    if plan_text("admin_user", "name", up.name, cfg("admin_user.name")):
        writes_user_partner["name"] = text(cfg("admin_user.name"))
    if text(up.email).lower() == login.lower():
        note("admin_user", "email", "OK", up.email, login, "matches the login")
    elif not text(up.email):
        note("admin_user", "email", "FILL", "(empty)", login, "empty")
        writes_user_partner["email"] = login
    else:
        note("admin_user", "email", "SKIP", up.email, login, "a different email exists; never overwritten")
    if "function" in up._fields:
        if plan_text("admin_user", "title (job position)", up.function, cfg("admin_user.title")):
            writes_user_partner["function"] = text(cfg("admin_user.title"))
    if plan_text("admin_user", "timezone", up.tz, wanted_tz, PLACEHOLDER_TIMEZONES):
        writes_user_partner["tz"] = wanted_tz
    photo = asset("admin_user.photo")
    if not photo:
        note("admin_user", "photo", "NO_VALUE", "", "", "no photo file in the config")
    else:
        current_size, current_sha = stored_image("res.partner", up.id, "image_1920")
        placeholder = (not current_size) or current_size <= 1024
        if current_sha == photo["sha1"]:
            note("admin_user", "photo", "OK", "same file as the config", photo["file"], "already the headshot")
        elif placeholder:
            note("admin_user", "photo", "FILL", "default avatar" if up.image_1920 else "(empty)",
                 "%s (%s bytes)" % (photo["file"], photo["bytes"]), "default avatar counts as empty")
            writes_user_partner["image_1920"] = photo["data"]
        else:
            note("admin_user", "photo", "SKIP",
                 "a photo is already set (%s bytes, sha1 %s)" % (current_size, current_sha[:12]),
                 photo["file"], "an existing photo is never overwritten")

# ---------------------------------------------------------------- write (apply mode only)
written = []
if APPLY:
    if writes_partner:
        partner.write(writes_partner)
        written += ["company.%s" % k for k in writes_partner]
    if writes_company:
        company.write(writes_company)
        written += ["company.%s" % k for k in writes_company]
    if writes_user_partner and len(users) == 1:
        users[0].partner_id.write(writes_user_partner)
        written += ["admin_user.%s" % k for k in writes_user_partner]
    E.flush_all()

mail_after = E["mail.mail"].sudo().search_count([]) if "mail.mail" in E else 0

mode = "APPLY" if APPLY else "DRY-RUN"
print("SEED %s db=%s config=%s transaction_read_only=%s" % (mode, db_name, CONFIG.get("_source", ""), readonly))
print("%-11s %-28s %-9s %-44s %-44s %s" % ("AREA", "FIELD", "ACTION", "CURRENT", "CONFIG", "REASON"))
for row in PLAN:
    print("%-11s %-28s %-9s %-44s %-44s %s" % (
        row["area"], row["field"], row["action"], row["current"][:44], row["wanted"][:44], row["reason"]))
counts = {}
for row in PLAN:
    counts[row["action"]] = counts.get(row["action"], 0) + 1
print("SUMMARY " + " ".join("%s=%s" % (k, v) for k, v in sorted(counts.items())))
print("MAIL mail_mail before=%s after=%s (seeding never sends mail)" % (mail_before, mail_after))
if APPLY:
    print("WRITTEN " + (", ".join(written) if written else "nothing"))
    if COMMIT:
        cr.commit()
        print("COMMITTED")
    else:
        cr.rollback()
        print("ROLLED BACK (apply without --commit is a rehearsal)")
else:
    cr.rollback()
    print("DRY RUN: nothing written")
print("PLAN_JSON " + json.dumps(PLAN, ensure_ascii=False))
