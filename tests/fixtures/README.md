# Contract fixtures

`backup_validation_mtn.json` is a projected response from MTN Cloud's
non-persisting `POST /api/backups/create`, observed on 2026-11-06.
Instance/container IDs and resource names were replaced with test values;
zone/account identifiers and arbitrary provider fields were omitted.
Selected account defaults and offered type flags retain the observed values.
The fixture is not a complete raw response or evidence of backup/restore success.

Use it to check parsing and target binding without credentials or live access.
Never save raw credentials, database options, provider configuration or logs
as fixtures. Document projection and identity substitutions when adding a
fixture derived from live data.
