# mech_app_ota

OTA JavaScript bundles for the MechSculpt app, served by Odoo 20. Depends on `jwt_provider2`.

## Releasing from a build machine (tools/ota.js)
One-time setup:
1. In Odoo, as an OTA Manager: your avatar > My Preferences > Security > Create API Key.
   The key is shown once. Administrators can make it permanent; others get at most 90 days.
2. In the React Native project, copy `tools/ota.js` to `scripts/ota.js` (Node 18+, no packages) and add
   `ota/` to `.gitignore`. Optional, in package.json:
   `"ota": "node scripts/ota.js"`.
3. Set `ODOO_URL` and `ODOO_API_KEY` as environment variables (or CI secrets). Never commit the key.
   Add `ODOO_DB` only if the server hosts several databases.

Every release (run from the project root; `--build` is the native build number of the store app):

    node scripts/ota.js release --platform android --build 42 --name "Fix payslip total" --publish
    node scripts/ota.js rollout <id> 50
    node scripts/ota.js rollout <id> 100
    node scripts/ota.js rollback <id>        # if something is wrong
    node scripts/ota.js list --platform android --build 42

`release` bundles the JavaScript, compiles it to Hermes bytecode, zips it and uploads it. Without
`--publish` it stays a draft (`publish <id>` later). Rollout starts at 10 % unless `--rollout` says otherwise.
`--build-only` only makes the zip, `--zip <file>` uploads a ready one, `--no-hermes` is for apps not using
Hermes, and `HERMESC=<path>` if the compiler is not found.

## Publish API
`Authorization: Bearer <API key>` of an OTA Manager. App login tokens and browser sessions are refused.

| Call | Body |
|---|---|
| `GET /api/mech/app/ota/bundles?platform=&build=` | latest 50 bundles with their counts |
| `POST /api/mech/app/ota/bundles` | multipart: `file`, `platform`, `build`, `name`, `release_notes`, `app_version`, `mandatory`, `rollout_percent` (default 10), `publish` |
| `POST /api/mech/app/ota/bundles/<id>/publish` | optional `{"rollout_percent": 10}` |
| `POST /api/mech/app/ota/bundles/<id>/rollout` | `{"rollout_percent": 50}` |
| `POST /api/mech/app/ota/bundles/<id>/rollback` | none |

401 bad or missing key, 403 not an OTA Manager, 400 invalid input, 404 unknown bundle,
409 wrong state or the same zip uploaded twice.

## Releasing by hand (OTA Manager)
1. Settings > App Releases > OTA Bundles > New. Choose platform and native build, upload the zip.
   Odoo numbers the bundle version itself.
2. Set Rollout % to 10, then Publish.
3. Watch Failed and Crashed. Raise Rollout % to 50, then 100. Use Roll Back if something is wrong.

A published zip can't be replaced or deleted. Fix it with a new bundle (Action > Duplicate, upload, Publish).
The OTA Manager group is given to the Administrator; add others on their user form.

## Tests
    odoo-bin -c odoo.conf -d testdb -u mech_app_ota --test-enable --test-tags /mech_app_ota --stop-after-init

## Notes for the mobile developer
The paths, fields and `{success, statusCode, data}` envelope are those of the integration guide (7 Dec 2026).
The token is optional on all three calls; a wrong or expired token is ignored, never a 401.

* `check`: `platform` and `build` are required (400 otherwise), `bundleVersion` defaults to 0.
  Always send `deviceId`: without it the device only gets bundles that are at 100 %.
* `report`: `bundleId`, `deviceId` and `status` are all required. 404 for an unknown or draft bundle.
  Repeats are counted, not duplicated, so retrying is safe.
* An `update` can carry a LOWER `bundleVersion` than the device has (after a roll back).
  The OTA library must install it; please verify `setupBundlePath` accepts a lower number.
* After the library restores the previous bundle because of a crash: report `rolled_back` with the
  id of the bundle that CRASHED, and set the stored `otaBundleVersion` back to the restored one.
  The server never offers that bundle to this device again.
* After 3 `failed` reports for one bundle, the server stops offering it to that device. So report
  `failed` only for download, checksum or install errors, not for being offline at the check.
* The store build number changed: reset the stored `otaBundleVersion` to 0.
* Zip the CONTENTS of `ota/android` or `ota/ios` (`index.android.bundle` / `main.jsbundle` plus assets),
  under 50 MB, no password.

## Not included
* Ed25519 bundle signing (optional in the guide).
* Request rate limiting: the guide suggests nginx, which Odoo.sh does not let you configure.
