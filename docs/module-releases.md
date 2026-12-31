<!-- SPDX-License-Identifier: Apache-2.0 -->
# Releasing and upgrading modules

This procedure applies to every client. Keep the release available outside the
live addons directory until the step that installs it.

## Why module code and upgrades must stay together

On December 30, 2026, the first attempt at an upgrade failed because
`erpforge_entra_sso` 1.6.2 code had already been put on disk before the
`homecare_*` modules were upgraded. All installed modules share one registry.
Loading that registry during the `homecare_*` upgrade also loaded the new SSO
code, which expected the `res_company.entra_home_greeting` column before the SSO
upgrade had created it. Restoring the previous SSO code let the `homecare_*`
upgrade finish; SSO was then copied and upgraded in its own step.

## Rule

Releases upgrade module by module, in dependency order (dependencies first).

- Put each module's new code on disk **only for its own upgrade step**, or
- upgrade **every module whose code changed in one `-u module_a,module_b` run**.

Do not copy the whole release into the live addons directory and then upgrade
only some of the modules. This includes custom modules from separate repositories
that are installed in the same database.

## Release steps

- [ ] Rehearse the same sequence on a neutralized test copy, starting from the current versions.
- [ ] Take and verify a backup of the database, filestore and current addons.
- [ ] Save the current addons as the baseline. Stop the ERP service, or otherwise keep it from loading partially changed code, during the change.
- [ ] For each step, copy only the modules for that step.
- [ ] Before running the upgrade or starting the service, run the check below. Stop if it fails.
- [ ] Run the upgrade for that step and confirm it succeeded before starting the next step.
- [ ] Save the upgraded step's addons as the baseline for the next step.
- [ ] After the last step, run the final version check, start the service, and run the database and host audits.
- [ ] If a step fails before it upgrades the database, restore the module code and the database together from the last consistent state. Do not start the service with mismatched code.

## Check before each upgrade

Export the database's module list with read-only access:

```bash
psql -d <database> -At \
  -c "SELECT name, coalesce(latest_version, ''), state FROM ir_module_module" \
  > /tmp/erpforge-modules.txt

python3 scripts/client-standard/check_upgrade_order.py \
  --previous /path/to/baseline-addons \
  --current /opt/erpforge/addons \
  --database-modules /tmp/erpforge-modules.txt \
  --upgrade module_a
```

The check changes nothing. It compares file contents, so it also catches changes
that did not bump a manifest version. With the database list, it ignores modules
that are not installed and detects version mismatches left by an earlier step.
Without the database list, it treats every existing module in the directories as
installed. For a combined upgrade, pass all changed modules to `--upgrade`,
comma-separated. Pass modules being installed to `--install`.

Chain the upgrade to the check so a failed check prevents it:

```bash
python3 scripts/client-standard/check_upgrade_order.py \
  --previous /path/to/baseline-addons --current /opt/erpforge/addons \
  --database-modules /tmp/erpforge-modules.txt --upgrade module_a \
  && <odoo command> -d <database> -u module_a --stop-after-init
```

Use the upgraded code as the next step's baseline:

Copy the current addons to a new baseline directory, or update the existing
baseline directory with `rsync -a --delete`, and pass that directory to the next check.

After the final step, export a fresh module list and run:

```bash
python3 scripts/client-standard/check_upgrade_order.py \
  --current /opt/erpforge/addons \
  --database-modules /tmp/erpforge-modules.txt
```

Exit code 0 means the check passed, 1 means the code and upgrade do not match,
and 2 means the check could not run.
