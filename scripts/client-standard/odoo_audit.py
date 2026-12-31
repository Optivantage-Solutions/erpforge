# SPDX-License-Identifier: Apache-2.0
"""Read-only audit of one client database against the client standard.

Runs inside ``odoo shell``. The host wrapper puts CONFIG (dict) in front.
The transaction is switched to read-only first and rolled back at the end.
Prints one line per check: CHECK|<id>|<PASS|FAIL|WARN|PENDING>|<detail>
Secrets are never printed; only whether they are set.
"""

import base64
import hashlib
import json
from datetime import datetime, timedelta

CONFIG = globals().get("CONFIG") or {}
RESULTS = []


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


def truthy(value):
    return text(value).lower() in {"1", "true", "yes", "on"}


def check(cid, status, detail=""):
    RESULTS.append((cid, status, text(detail).replace("\n", " ")))


def image_info(value):
    if not value:
        return 0, ""
    raw = base64.b64decode(value)
    return len(raw), hashlib.sha1(raw).hexdigest()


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


def version_tuple(value):
    parts = []
    for piece in text(value).split("."):
        parts.append(int(piece) if piece.isdigit() else 0)
    return tuple(parts)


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


def avatar_bytes(value):
    if not value:
        return b""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    content = getattr(value, "content", None)
    if isinstance(content, (bytes, bytearray, memoryview)):
        return bytes(content)
    raise ValueError("unsupported binary value")


def is_default_avatar(person):
    """True only when the stored image is missing or equals an Odoo default avatar."""
    cr.execute(
        "SELECT id, COALESCE(checksum, '') FROM ir_attachment "
        "WHERE res_model = 'res.partner' AND res_id = %s AND res_field = 'image_1920' "
        "ORDER BY id DESC LIMIT 1",
        (person.id,),
    )
    row = cr.fetchone()
    if not row:
        return True
    attachment = E["ir.attachment"].sudo().browse(row[0])
    try:
        raw = avatar_bytes(attachment.raw)
    except Exception:
        # Unreadable image: treat as an existing image so it is never overwritten.
        return False
    if not raw:
        return False
    if hasattr(person, "_avatar_generate_svg") and person.name:
        try:
            if raw == avatar_bytes(person._avatar_generate_svg()):
                return True
        except Exception:
            pass

    # Odoo generated the same initials SVG when the user had an earlier name.
    # Match the complete generated templates, not the size of the file.
    try:
        svg = raw.decode("utf-8")
    except UnicodeDecodeError:
        svg = ""
    generated = (
        r'<\?xml version="1\.0" encoding="UTF-8" \?><svg height="180" width="180" '
        r'xmlns="http://www\.w3\.org/2000/svg" xmlns:xlink="http://www\.w3\.org/1999/xlink">'
        r'<rect fill="#[0-9A-Fa-f]{6}" height="180" width="180"/>'
        r'<text fill="#ffffff" font-size="96" text-anchor="middle" x="90" y="125" '
        r'font-family="sans-serif">(?:&#?\w+;|[^<>&])</text></svg>',
    )
    generated_text = (
        r"<\?xml version='1\.0' encoding='UTF-8' \?><svg height='180' width='180' "
        r"xmlns='http://www\.w3\.org/2000/svg'>"
        r"<rect fill='#[0-9A-Fa-f]{6}' height='180' width='180'/>"
        r"<text fill='#ffffff' font-size='(?:104|86)' font-weight='bold' text-anchor='middle' "
        r"x='90' y='124' font-family='sans-serif'>[^<>]{1,20}</text></svg>"
    )
    import re
    if svg and (re.fullmatch("".join(generated), svg) or re.fullmatch("".join(generated_text), svg)):
        return True

    digest = hashlib.sha1(raw).hexdigest()
    try:
        from odoo.tools.misc import file_open
        for path in (
            "base/static/img/avatar_grey.png",
            "base/static/img/avatar_placeholder_company.png",
            "base/static/img/avatar_placeholder_delivery.png",
            "base/static/img/avatar_placeholder_invoice.png",
            "base/static/img/avatar_placeholder_other.png",
        ):
            try:
                with file_open(path, "rb") as handle:
                    if hashlib.sha1(handle.read()).hexdigest() == digest:
                        return True
            except OSError:
                continue
    except ImportError:
        pass
    return False


E = env(su=True)  # noqa: F821
cr = E.cr
cr.execute("SET TRANSACTION READ ONLY")
cr.execute("SHOW transaction_read_only")
readonly = cr.fetchone()[0]
if readonly != "on":
    raise RuntimeError("ABORT: audit could not switch the transaction to read-only")
db_name = cr.dbname

ICP = E["ir.config_parameter"].sudo()


def param(key):
    rec = ICP.search([("key", "=", key)], limit=1)
    return text(rec.value) if rec else ""


expected_db = text(cfg("client.database"))
check("db.name", "PASS" if not expected_db or expected_db == db_name else "FAIL",
      "database %s, config expects %s" % (db_name, expected_db or "(any)"))

# modules
Module = E["ir.module.module"].sudo()


def module_state(name):
    mod = Module.search([("name", "=", name)], limit=1)
    return (mod.state, text(mod.latest_version)) if mod else ("missing", "")


sso_state, sso_version = module_state("erpforge_entra_sso")
standard_version = text(cfg("standard.entra_sso_version")) or "20.0.1.5.1"
if sso_state != "installed":
    check("module.erpforge_entra_sso", "FAIL", "state %s" % sso_state)
elif version_tuple(sso_version) >= version_tuple(standard_version):
    check("module.erpforge_entra_sso", "PASS", "%s (standard %s or newer)" % (sso_version, standard_version))
else:
    check("module.erpforge_entra_sso", "FAIL", "%s is older than standard %s" % (sso_version, standard_version))

products_setting = text(cfg("standard.products_app")) or "required"
needs_products = any(module_state(name)[0] == "installed" for name in ("sale", "sale_management", "stock"))
products_state, products_version = module_state("erpforge_products_app")
if products_setting == "disabled":
    check("module.erpforge_products_app", "INFO", "disabled for this client")
elif products_setting != "required":
    check("module.erpforge_products_app", "FAIL", "standard.products_app must be required or disabled")
elif not needs_products:
    check("module.erpforge_products_app", "INFO", "neither Sales nor Inventory is installed")
elif products_state != "installed":
    check("module.erpforge_products_app", "FAIL", "state %s" % products_state)
elif version_tuple(products_version) < version_tuple("20.0.1.0.0"):
    check("module.erpforge_products_app", "FAIL", "%s is older than 20.0.1.0.0" % products_version)
else:
    check("module.erpforge_products_app", "PASS", products_version)
    if module_state("erpforge_showroom_catalog")[0] == "installed":
        bridge_state, _ = module_state("erpforge_products_app_showroom")
        check("module.erpforge_products_app_showroom", "PASS" if bridge_state == "installed" else "FAIL",
              "state %s" % bridge_state)

ldap_state, _ = module_state("auth_ldap")
check("module.auth_ldap_absent", "PASS" if ldap_state != "installed" else "FAIL",
      "auth_ldap %s (it would bypass strict Microsoft-only sign-in)" % ldap_state)

installed = Module.search([("state", "=", "installed")])
custom = sorted(
    "%s=%s" % (m.name, m.latest_version)
    for m in installed
    if "odoo s.a." not in text(m.author).lower()
)
check("module.shared_custom", "INFO", ", ".join(custom) or "none")
check("module.installed_count", "INFO", str(len(installed)))

# sign-in security
sso_only = param("erpforge_entra_sso.sso_only")
strict = param("erpforge_entra_sso.sso_only_strict")
check("sso.sso_only", "PASS" if truthy(sso_only) else "FAIL", "sso_only=%s" % (sso_only or "(unset)"))
check("sso.strict", "PASS" if truthy(strict) else "FAIL", "sso_only_strict=%s" % (strict or "(unset)"))
break_glass = param("erpforge_entra_sso.break_glass_enabled")
check("sso.break_glass_off", "PASS" if not truthy(break_glass) else "FAIL",
      "break_glass_enabled=%s" % (break_glass or "(unset)"))
allow = param("erpforge_entra_sso.password_totp_logins")
check("sso.password_allowlist_empty", "PASS" if not allow else "WARN",
      "password_totp_logins %s" % ("empty" if not allow else "has entries"))

for key, label in (("erpforge_entra_sso.tenant_id", "entra.tenant_id"), ("erpforge_entra_sso.client_id", "entra.client_id")):
    stored = param(key)
    wanted = text(cfg(label))
    if not stored:
        check("sso." + key.rsplit(".", 1)[1], "WARN", "not stored in the database (may be set by environment)")
    elif wanted and stored.lower() != wanted.lower():
        check("sso." + key.rsplit(".", 1)[1], "FAIL", "stored value differs from the config")
    else:
        check("sso." + key.rsplit(".", 1)[1], "PASS", "set")
import os

if param("erpforge_entra_sso.client_secret"):
    check("sso.client_secret", "PASS", "client secret set")
elif os.environ.get("ERPFORGE_ENTRA_CLIENT_SECRET"):
    check("sso.client_secret", "PASS", "client secret set in the environment")
else:
    check("sso.client_secret", "FAIL", "client secret missing")
expires = param("erpforge_entra_sso.client_secret_expires")
if not expires:
    check("sso.client_secret_expiry_recorded", "FAIL", "expiry not recorded")
else:
    try:
        exp_date = datetime.strptime(expires[:10], "%Y-%m-%d")
        soon = exp_date - datetime.now() < timedelta(days=30)
        check("sso.client_secret_expiry_recorded", "WARN" if soon else "PASS",
              "expires %s%s" % (expires, " (within 30 days)" if soon else ""))
    except ValueError:
        check("sso.client_secret_expiry_recorded", "WARN", "expiry recorded as %r" % expires)

scope = param("auth_signup.invitation_scope")
check("signup.invitation_only", "PASS" if scope == "b2b" else "FAIL", "auth_signup.invitation_scope=%s" % (scope or "(unset)"))
reset = param("auth_signup.reset_password")
check("signup.reset_password_off", "PASS" if not truthy(reset) else "FAIL",
      "auth_signup.reset_password=%s" % (reset or "(unset)"))

base_url = param("web.base.url")
domain = text(cfg("client.domain"))
frozen = param("web.base.url.freeze")
url_ok = base_url.startswith("https://") and (not domain or base_url.rstrip("/").lower() == "https://" + domain.lower())
check("url.base_https", "PASS" if url_ok else "FAIL", "web.base.url=%s" % base_url)
check("url.frozen", "PASS" if truthy(frozen) else "FAIL", "web.base.url.freeze=%s" % (frozen or "(unset)"))

# users
Users = E["res.users"].sudo().with_context(active_test=False)
admin2 = Users.browse(2).exists()
if admin2:
    check("users.default_admin_archived", "PASS" if not admin2.active else "FAIL",
          "uid 2 login %s active=%s" % (admin2.login, admin2.active))
else:
    check("users.default_admin_archived", "WARN", "uid 2 does not exist")

login = text(cfg("admin_user.login"))
owner = Users.search([("login", "=ilike", login)])
if len(owner) != 1:
    check("users.owner_admin", "FAIL", "%d users with login %s" % (len(owner), login))
else:
    is_admin = owner.has_group("base.group_system")
    ok = owner.active and is_admin and text(owner.partner_id.email).lower() == login.lower()
    check("users.owner_admin", "PASS" if ok else "FAIL",
          "uid %s active=%s admin=%s email=%s" % (owner.id, owner.active, is_admin, owner.partner_id.email or "(empty)"))
    wanted_name = text(cfg("admin_user.name"))
    if wanted_name:
        check("users.owner_name", "PASS" if text(owner.partner_id.name) == wanted_name else "FAIL",
              "name %s" % owner.partner_id.name)
    wanted_title = text(cfg("admin_user.title"))
    title = text(owner.partner_id.function)
    if wanted_title:
        check("users.owner_title", "PASS" if title == wanted_title else "FAIL", "title %s" % (title or "(empty)"))
    else:
        check("users.owner_title", "INFO", "title %s (no title in config)" % (title or "(empty)"))
    tz = text(owner.partner_id.tz)
    check("users.owner_timezone", "PASS" if tz == text(cfg("company.timezone")) else "FAIL", "tz %s" % (tz or "(empty)"))
    size, sha = stored_image("res.partner", owner.partner_id.id, "image_1920")
    photo = (CONFIG.get("_assets") or {}).get("admin_user.photo")
    if is_default_avatar(owner.partner_id):
        check("users.owner_photo", "FAIL", "no photo or Odoo default avatar (%d bytes)" % size)
    elif photo and sha == photo["sha1"]:
        check("users.owner_photo", "PASS", "headshot from the config (%d bytes)" % size)
    else:
        check("users.owner_photo", "WARN", "a photo is set (%d bytes, sha1 %s) but it is not the config headshot" % (size, sha[:12]))

assistants = Users.search([("login", "=like", "%assistant%"), ("active", "=", True)])
cr.execute("SELECT user_id, expiration_date FROM res_users_apikeys")
keys = {}
for uid, exp in cr.fetchall():
    keys.setdefault(uid, []).append(exp)
if not assistants:
    check("users.assistant_api_key", "FAIL", "no active assistant user")
for a in assistants:
    k = keys.get(a.id, [])
    exp = ", ".join(str(e) if e else "no expiry" for e in k) or "none"
    check("users.assistant_api_key", "PASS" if k else "FAIL",
          "uid %s %s: %d API key(s), expiry %s, admin=%s" % (a.id, a.login, len(k), exp, a.has_group("base.group_system")))

# company record
company = E["res.company"].sudo().search([], order="id", limit=1)
partner = company.partner_id
legal = text(cfg("company.legal_name"))
display = text(cfg("signin.display_name")) or text(cfg("company.display_name"))
name = text(company.name)
if name.lower() == legal.lower():
    check("company.legal_name", "PASS", "company name is the legal name")
elif name.lower() == display.lower():
    check("company.legal_name", "FAIL", "company name is the friendly name %r, legal name is %r" % (name, legal))
elif name.lower() in {"my company", "yourcompany"}:
    check("company.legal_name", "FAIL", "company name is still the Odoo default %r" % name)
else:
    check("company.legal_name", "FAIL", "company name %r differs from legal name %r" % (name, legal))

logo_size, logo_sha = stored_image("res.company", company.id, "logo")
if not logo_size:
    logo_size, logo_sha = stored_image("res.partner", partner.id, "image_1920")
logo_asset = (CONFIG.get("_assets") or {}).get("company.logo")
if company.uses_default_logo or not logo_size:
    check("company.logo", "FAIL", "Odoo default logo")
elif logo_asset and logo_sha == logo_asset["sha1"]:
    check("company.logo", "PASS", "config logo (%d bytes)" % logo_size)
else:
    check("company.logo", "WARN", "a custom logo is set (%d bytes, sha1 %s), not the config file" % (logo_size, logo_sha[:12]))

for field, path in (
    ("street", "company.street"),
    ("street2", "company.street2"),
    ("city", "company.city"),
    ("zip", "company.zip"),
    ("phone", "company.phone"),
    ("email", "company.email"),
):
    wanted = text(cfg(path))
    current = text(partner[field]) if field in partner._fields else ""
    if not wanted:
        check("company." + field, "INFO", "%s (no value in config)" % (current or "(empty)"))
    elif not current:
        check("company." + field, "FAIL", "empty, config has %s" % wanted)
    elif current.lower() == wanted.lower() or (field == "zip" and current.split("-")[0] == wanted.split("-")[0]):
        check("company." + field, "PASS", current)
    else:
        check("company." + field, "FAIL", "%s, config has %s" % (current, wanted))
for field, path in (("state_id", "company.state"), ("country_id", "company.country")):
    wanted = text(cfg(path)).upper()
    current = partner[field].code if partner[field] else ""
    label = field.split("_")[0]
    if not wanted:
        check("company." + label, "INFO", current or "(empty)")
    else:
        check("company." + label, "PASS" if current == wanted else "FAIL", "%s, config has %s" % (current or "(empty)", wanted))
website = text(partner.website)
wanted_site = text(cfg("company.website"))
if wanted_site:
    check("company.website", "PASS" if same_url(website, wanted_site) else "FAIL",
          "%s, config has %s" % (website or "(empty)", wanted_site))

if "tz" in company._fields:
    ctz = text(company.tz)
    check("company.timezone", "PASS" if ctz == text(cfg("company.timezone")) else "FAIL", "company tz %s" % (ctz or "(empty)"))
check("company.currency", "PASS" if company.currency_id.name == text(cfg("company.currency")).upper() else "FAIL",
      "currency %s" % company.currency_id.name)
lang = E["res.lang"].sudo().with_context(active_test=False).search([("code", "=", "en_US")], limit=1)
check("company.date_format", "PASS" if lang and lang.date_format == text(cfg("company.date_format")) else "FAIL",
      "en_US date format %s" % (lang.date_format if lang else "(no en_US)"))

# sign-in branding
brand_fields = [f for f in company._fields if f.startswith("entra_login_")]
if not brand_fields:
    check("signin.branding", "PENDING", "sign-in branding fields are not installed (friendly name %r would be used)" % display)
    headline_wanted = text(cfg("signin.welcome_headline"))
    check("signin.welcome_headline", "PENDING", "branding not installed; standard welcome is %r"
          % (headline_wanted or ("Welcome to %s" % display)))
else:
    stored_display = text(company.entra_login_display_name)
    effective = stored_display or name
    check("signin.display_name", "PASS" if effective.lower() == display.lower() else "FAIL",
          "effective display name %r (stored %r), config %r" % (effective, stored_display, display))
    for field, path in (
        ("entra_login_description", "signin.description"),
        ("entra_login_brand_color", "signin.brand_color"),
    ):
        wanted = text(cfg(path))
        current = text(company[field])
        if not wanted:
            check("signin." + field, "INFO", current or "(empty)")
        elif current.lower() == wanted.lower():
            check("signin." + field, "PASS", current)
        elif not current and field == "entra_login_support_contact":
            check("signin." + field, "WARN", "empty; module default support contact is used")
        else:
            check("signin." + field, "FAIL", "%s, config has %s" % (current or "(empty)", wanted))
    home = text(company.entra_login_homepage_url) or website
    wanted_home = text(cfg("signin.homepage")) or wanted_site
    check("signin.homepage", "PASS" if same_url(home, wanted_home) else "FAIL",
          "effective homepage %s" % (home or "(none)"))

    support_wanted = text(cfg("signin.support_contact"))
    support_now = text(company.entra_login_support_contact)
    if support_wanted:
        check("signin.support_contact", "PASS" if support_now.lower() == support_wanted.lower() else "FAIL",
              "%s, config has %s" % (support_now or "(empty)", support_wanted))
    else:
        check("signin.support_contact", "PASS" if not support_now else "INFO",
              "%s (config leaves it empty: module default support contact)" % (support_now or "(empty)"))
    headline_wanted = text(cfg("signin.welcome_headline"))
    headline_fields = [f for f in brand_fields if "welcome" in f or "headline" in f]
    if not headline_fields:
        check("signin.welcome_headline", "PENDING",
              "no welcome headline field in this version; config wants %s" % (repr(headline_wanted) if headline_wanted else "the default"))
    else:
        headline_now = text(company[headline_fields[0]])
        effective_headline = headline_now or ("Welcome to %s" % effective)
        wanted_headline = headline_wanted or ("Welcome to %s" % display)
        check("signin.welcome_headline", "PASS" if effective_headline == wanted_headline else "FAIL",
              "shows %r, standard %r" % (effective_headline, wanted_headline))

# mail
out_servers = E["ir.mail_server"].sudo().with_context(active_test=False).search_count([])
check("mail.no_outgoing_server", "PASS" if out_servers == 0 else "WARN", "%d outgoing mail server(s)" % out_servers)
if "fetchmail.server" in E:
    in_servers = E["fetchmail.server"].sudo().with_context(active_test=False).search_count([])
    check("mail.no_incoming_server", "PASS" if in_servers == 0 else "WARN", "%d incoming mail server(s)" % in_servers)
if "mail.mail" in E:
    Mail = E["mail.mail"].sudo()
    sent = Mail.search_count([("state", "=", "sent")])
    queued = Mail.search_count([("state", "=", "outgoing")])
    failed = Mail.search_count([("state", "=", "exception")])
    check("mail.queue", "PASS" if queued == 0 else "WARN", "sent=%d outgoing=%d exception=%d" % (sent, queued, failed))

cr.rollback()
print("AUDIT db=%s config=%s transaction_read_only=%s" % (db_name, CONFIG.get("_source", ""), readonly))
for cid, status, detail in RESULTS:
    print("CHECK|%s|%s|%s" % (cid, status, detail))
counts = {}
for _, status, _ in RESULTS:
    counts[status] = counts.get(status, 0) + 1
print("AUDIT_SUMMARY " + " ".join("%s=%d" % kv for kv in sorted(counts.items())))
print("AUDIT_JSON " + json.dumps([{"id": c, "status": s, "detail": d} for c, s, d in RESULTS], ensure_ascii=False))
