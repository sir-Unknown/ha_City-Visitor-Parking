# AGENTS.md — Development Guide (Home Assistant Custom Integration: City Visitor Parking)

## 1) Purpose

This repository contains a Home Assistant custom integration that wraps the async library `pycityvisitorparking` to manage Dutch municipal visitor parking in a consistent, Home Assistant-native way.

Key goals:

- HA-native UX: config flow, options flow, reauth, diagnostics, translations, services, and frontend behavior.
- Strict async behavior and reliable runtime operation.
- Generic HA surface: avoid provider-specific concepts, fields, and user-facing terminology.
- Provider-specific API behavior, parsing logic, request quirks, and municipality-specific backend handling MUST live in `pycityvisitorparking`, not in this integration.
- Installable from the Home Assistant Marketplace, but architected and implemented as if it were an official Home Assistant integration to make future migration straightforward.

## 2) Current Repo Shape

Treat this repository as four connected surfaces that must stay aligned:

- Python Home Assistant integration code in `custom_components/city_visitor_parking/`
- A custom frontend bundle in `custom_components/city_visitor_parking/frontend/`
- A websocket API layer used by the frontend and tests
- GitHub automation for validation, labeling, dependency review, and release packaging

Changes in one surface often require follow-up updates in the others.

## 3) Official-compatibility requirements

Treat this repository as "official-ready":

- Follow Home Assistant Core integration patterns and conventions.
- No Marketplace-specific runtime shortcuts; the Marketplace is only a distribution channel. It replaced HACS in Home Assistant 2026.11. Say "Marketplace" in text; `hacs.json` and `hacs/action` keep their names.
- Use standard `manifest.json` requirements and hassfest-friendly translations and schemas.
- Avoid brittle assumptions about file paths, working directories, or runtime environment.
- Keep module naming and responsibilities aligned with official integrations:
  - `const.py`, `config_flow.py`, `coordinator.py`, `services.py`, `diagnostics.py`, `sensor.py`

Document any migration steps in project docs when needed.

## 3.1) HA Core and HA Frontend compatibility

Treat Home Assistant Core and Home Assistant Frontend as the compatibility baseline for implementation style, testing, copy, and review workflow.

### HA Core alignment

- Prefer patterns used by mature Gold/Platinum-quality Home Assistant integrations when choosing structure, naming, or error handling.
- Keep tests fully typed where practical; test function parameters SHOULD use concrete type annotations.
- Do not rewrite commit history after review has started; avoid amend, squash, or rebase once feedback is in progress unless explicitly requested.
- Pull request titles MUST follow the repository's standard conventional format, using a recognized prefix such as `feat:`, `fix:`, `docs:`, `chore:`, `refactor:`, `perf:`, `ci:`, `deps:`, `test:`, or `tests:` so CI label automation can categorize the PR correctly.

### HA Frontend alignment

- User-facing text MUST be localization-friendly, concise, and consistent with Home Assistant terminology.
- Prefer Home Assistant wording conventions:
  - use "add" / "remove" for attaching or detaching existing items
  - use "create" / "delete" for creating or permanently removing items
- Frontend assets, cards, dialogs, editors, and configuration UX MUST follow Home Assistant frontend expectations for accessibility, responsive behavior, error states, and internationalization.
- Avoid hardcoded UI copy when translation keys or shared wording patterns are appropriate.

### Compatibility rule

- If a local repository convention conflicts with HA Core or HA Frontend conventions, resolve it in favor of the option that is most likely to remain acceptable in an eventual Home Assistant Core migration.

## 4) Quality scale target

- Maintain `custom_components/city_visitor_parking/quality_scale.yaml` rule-by-rule with implemented or exempt status.

If any rule is not implemented, document an explicit exemption and rationale.

Progress is tracked in `custom_components/city_visitor_parking/quality_scale.yaml`. It is an internal tracking file and MUST NOT be presented as an official quality-scale claim. `manifest.json` declares no `quality_scale`. Keep code, tests, docs, diagnostics, and CI aligned with the rules marked `done` in that file.

## 5) Releases & versioning

- Versions MUST come from GitHub Releases.
- For every version bump:
  - update `custom_components/city_visitor_parking/manifest.json` `version` to the new release version
  - publish a GitHub Release, not just a tag
  - use a tag name matching the integration version, preferably `v1.2.3`

Release automation and release notes MUST stay aligned with `.github/workflows/release.yml`. No workflow drafts releases: a release exists only when it is created by hand from a tag, so no second draft can appear on the same tag.

### Release notes

Write the notes of every release by hand. Stable releases start from `.github/release-notes.md`, pre-releases from `.github/prerelease-notes.md`. Keep the `PYCVP_VERSION_PLACEHOLDER` text of the stable template: `release.yml` replaces it with the library version of the build.

```bash
cp .github/release-notes.md notes.md   # fill it in
gh release create vX.Y.Z --verify-tag --draft --title vX.Y.Z --notes-file notes.md
```

### Build before publishing

For both stable releases and pre-releases, create or select a draft for an existing tag. After `Validate` succeeds, run the `Release` workflow from `main` with that tag. Approve the `release` environment in the Actions run under **Review deployments**. Publish only when `build-release` succeeds and `city_visitor_parking.zip` is attached to the draft. This keeps the release out of the Marketplace until it can be installed. Required reviewers are configured in the repository settings.

If nothing changed under `custom_components/` since the last stable release, the workflow skips packaging. Do not publish that draft as an installable release.

### Pre-releases

Stable releases (`vX.Y.Z`) are built from `main` and pin the latest stable `pycityvisitorparking` release. A pre-release is a test build of one branch: a feature branch, or a temporary test branch from `main` that is never merged. There is no long-lived `beta` branch. `pyCityVisitorParking` uses the same model (see its `docs/RELEASING.md`).

- Branch every feature from `main` and open a pull request to `main`. Changes that only make sense with a library pre-release (the pre-release pin, for example `pycityvisitorparking==0.6.0b1`, and `providers.yaml` entries for providers that exist only in that pre-release) live on that feature branch.
- Keep the feature branch current by merging `main` into it before tagging a pre-release.
- Tag the head of the feature branch with an annotated tag `vX.Y.Z-<branch-slug>.N`, for example `v0.1.43-rotterdam-provider.1`. `X.Y.Z` is the next stable version; `N` is the next free number for that name. Never move or reuse a published tag; fix problems with a new number.
- Wait for the `Validate` run on the tag to succeed, then create the draft pre-release from the existing tag: `gh release create <tag> --verify-tag --prerelease --draft --target <branch>`.
- Write the release body from `.github/prerelease-notes.md` (see "Pre-release notes" below), so testers cannot mistake a pre-release for a general update. Keep the release title to the tag.
- `release.yml` builds with the requirement pinned in `manifest.json` on the tagged commit. A `**PyPI:**` or `**Commit:**` line in the release body overrides it; leave both out unless a different library build is needed.
- Merge the pull request only after the pre-release was tested and approved. A pull request that pins a library pre-release cannot merge: the `Release policy` check fails until the branch pins the latest stable release.
- Two features that must be tested together go on a temporary integration branch from `main` that merges both; delete it after testing.
- Create releases as drafts and publish only when the maintainer asks for it.
- If `main` already holds changes that must not ship yet, release a patch from a branch off the last stable tag (for example `git switch -c fix/some-fix v0.1.42`): cherry-pick the fix, tag the patch version on that branch, wait for `Validate` on the tag, and create the release by hand from it.

Steps, for example for branch `fix/some-change`:

```bash
cp .github/prerelease-notes.md notes.md                          # fill it in
git tag -a v0.1.43-some-change.1 -m "Pre-release: test some change"
git push origin v0.1.43-some-change.1
gh run list --workflow Validate --branch v0.1.43-some-change.1   # wait for success
gh release create v0.1.43-some-change.1 --verify-tag --prerelease --draft \
  --target fix/some-change --title v0.1.43-some-change.1 --notes-file notes.md
gh workflow run release.yml --ref main -f tag=v0.1.43-some-change.1
# Approve the deployment; wait for build-release to succeed and check the zip.
gh release edit v0.1.43-some-change.1 --draft=false               # publish when asked
```

### Pre-release notes

Home Assistant shows the release body in its update dialog, right above the Update button. Write it for the person who clicks Update, not for a reviewer:

- **Caution block:** one plain sentence: what is tested, that it is not a stable release, and what is not verified. No heading inside the block: the update dialog runs a heading into the text after it.
- **Action first:** when this version fixes a problem of an earlier pre-release, the first section says what went wrong for the user, what to do, and what happens then.
- **Cumulative list:** `New since <last stable version>` lists every change of the pre-release series, one line each, in what the user notices. Testers then never need the notes of earlier pre-releases.
- **Close** with what to keep disabled while testing and a short link where to report.
- **Leave out:** tracebacks and exception names, branch names, pull request numbers other than the report link, library pins, and implementation detail. They belong in the pull request.
- **No pins in the body:** a `**PyPI:**` or `**Commit:**` line is the build override described above, not information for testers.
- **Stable releases:** the same applies to the notes of a stable release (`.github/release-notes.md`): the important-use block stays, the list says what the user notices.

### Pre-releases across both repositories

When a feature needs a library change:

1. Library: open the pull request in `pyCityVisitorParking` and publish a library pre-release `vX.Y.ZbN` from its head.
2. Integration: on the feature branch, pin `pycityvisitorparking==X.Y.ZbN` in `manifest.json` and `pyproject.toml`, refresh `uv.lock`, and tag an integration pre-release.
3. Test both together. Fix problems with a new library `bN` and a new integration pre-release that pins it.
4. After approval, merge the library pull request and publish the stable library release.
5. Pin that stable release on the integration feature branch, merge its pull request, and release the integration from `main`.

## 6) CI requirements

The repository currently relies on GitHub Actions workflows for validation, labeling, dependency review, and release packaging. Treat these workflows as part of the product surface, not as incidental tooling.

### Required validation areas

- Marketplace validation using `hacs/action`
- Hassfest validation using `home-assistant/actions/hassfest`
- Python quality checks
- Python type checks (a step of the `Python tests` job)
- Python tests
- Frontend quality checks
- Release policy validation
- Dependency review
- PR labeling and release categorization

### Current repo workflow expectations

- Python development and CI use `uv` with dependency groups from `pyproject.toml`.
- Frontend development and CI use the bundle under `custom_components/city_visitor_parking/frontend/`.
- Treat PR labeling, dependency review, and release packaging workflows as part of the maintained repository surface.
- The `Validate` workflow runs on pushes to `main`, on pushed tags, and on all pull requests. `release.yml` requires a successful `Validate` run on the release commit; for a pre-release that is the run on its tag.

## 7) Hard rules

### Async & I/O

- Async-only. No blocking calls in integration runtime code.
- Do not perform HTTP directly from integration modules; only `pycityvisitorparking` uses aiohttp for provider communication.
- Inject a dedicated session per config entry from `aiohttp_client.async_create_clientsession(hass)` into `pycityvisitorparking.Client`, so cookie-based provider logins of different entries never share a cookie jar.
- Never call `close()` on HA-created sessions; HA detaches entry sessions on unload, and short-lived config flow sessions use `auto_cleanup=False` plus `detach()`.

### Provider abstraction

- Do not add hardcoded provider-specific logic, provider-specific API branching, municipality-specific hacks, or provider-specific field handling in the Home Assistant integration.
- If behavior is specific to one provider or municipality, it MUST be implemented in `pycityvisitorparking` and exposed through a generic integration-facing contract.
- The integration may select a configured provider, but it MUST NOT become the place where provider quirks are embedded.

### Privacy & security

- Never log credentials, tokens, raw license plates, or other PII.
- Mask plates if they ever appear outside the library boundary, for example `AB***12`.
- Diagnostics MUST redact sensitive data.
- Error messages, service exceptions, websocket errors, and logs MUST avoid leaking PII.

### Code quality

- Docstrings required for all public modules, classes, and functions.
- Add inline comments for non-obvious logic such as flow branching, validation, time handling, fallback updates, routing, frontend resource registration, or websocket contract handling.
- Prefer typing throughout.
- Use a typed config entry alias for `entry.runtime_data`.

## 8) Development workflow

### Branch workflow

- Branch from `main` and open a pull request to `main`. There is no `dev` or `beta` branch.
- Do not push partial, half-reviewed, or long-running multi-commit work directly to `main`.
- Keep feature branches focused on one clustered change set and do not use long-lived catch-all branches for unrelated work.
- Feature branches SHOULD use a conventional prefix such as `feat/`, `fix/`, `refactor/`, `docs/`, `ci/`, `deps/`, `test/`, or `tests/`.
- Do not add agent-related prefixes or suffixes such as `[codex]`, `[agent]`, or similar markers in branch names, commit titles, or pull request titles.
- Keep feature branches current with `main` as needed, but do not rewrite shared history once review is in progress unless explicitly requested.
- After a feature branch is merged, delete it on GitHub and clean up the local branch as soon as it is no longer needed unless there is an explicit reason to keep it temporarily.

### Python workflow

Use `uv` for local Python commands and dependency resolution.

Preferred commands:

- `uv run --only-group dev ruff check .`
- `uv run --only-group dev ruff format --check .`
- `uv sync --group test --no-install-project`
- `uv run mypy custom_components/city_visitor_parking`: the strict checks of Home Assistant Core, also run in CI. Use `CityVisitorParkingConfigEntry` instead of `ConfigEntry` for entries of this integration.
- `uv run pytest tests/components/city_visitor_parking`

### Frontend workflow

Frontend code lives in `custom_components/city_visitor_parking/frontend/`.

If frontend files change, run:

- `yarn install`
- `yarn build`
- `yarn lint`
- `yarn test`

If frontend output or frontend translation assets are expected by runtime code, confirm they remain compatible with the backend registration logic in `custom_components/city_visitor_parking/__init__.py`.

## 9) Dependency policy

### Version alignment

- Keep `pycityvisitorparking` pinned consistently in both:
  - `pyproject.toml`
  - `custom_components/city_visitor_parking/manifest.json`
- On `main`, the pin MUST be the latest stable PyPI release. The `Release policy` job enforces this.
- On a feature branch that is tested in a pre-release, the pin MAY be a library pre-release (`==X.Y.ZbN`). `manifest.json` and `pyproject.toml` MUST still match, and `uv.lock` MUST be refreshed. The "latest on PyPI" comparison in `Release policy` then fails on the pull request, which blocks merging until the stable pin is in; it does not run on pre-release tags.

### CI-sensitive dependency changes

- Be careful when bumping Home Assistant test dependencies.
- `pytest-homeassistant-custom-component` may pin compatible versions of `pytest`, `pytest-cov`, and related packages.
- Do not accept dependency bumps that make the `uv` dependency graph unsatisfiable in CI.
- If dependency review has temporary advisory exceptions, remove them as soon as upstream constraints allow.

### Dependency automation

- Keep `.github/dependabot.yml` aligned with real repository constraints.
- If a dependency must stay pinned for CI compatibility, document that in config comments and avoid allowing automated PRs to repeatedly propose broken combinations.

## 10) Provider mapping via providers.yaml

### Source of truth

- `custom_components/city_visitor_parking/providers.yaml` maps municipality to provider configuration.
- Load it via `importlib.resources`; do not depend on filesystem-relative assumptions.

### Config flow dropdown

- Config flow MUST present a municipality dropdown built from `providers.yaml`, plus `Other`.
- If a known municipality is selected, the provider config must be applied automatically.
- If `Other` is selected, prompt for manual entry:
  - `provider_id` from `pycityvisitorparking.Client.list_providers()`
  - `municipality_name`
  - `base_url`
  - `api_url`
- Manual provider configs are stored in config entry data only and must not be written back to YAML.

### Providers that exist only in a library pre-release

- The municipality dropdown does not check whether the installed library knows a provider. An entry for a provider missing from the pinned library would be offered to users and fail at setup.
- Therefore add such entries only on the feature branch that pins the library pre-release, and never on `main` until `main` pins a stable library that contains the provider.

## 11) Config entry lifecycle

### Config flow requirements

Steps:

1. Select municipality
2. If `Other`, enter manual municipality/provider config
3. Enter credentials
4. Validate connection/login with a safe test call
5. Fetch permits and select `permit_id`

### Entry identity & title

- Set a stable `unique_id` and prevent duplicates.
- Preferred `unique_id` strategy: include `provider_id` and `permit_id` if stable and non-PII.
- Entry title and device name MUST be unique and follow `"{municipality_name} - {permit_id}"`. Users who want shorter names rename the device in Home Assistant; the integration has no description field.

### Setup/unload

- `async_setup_entry` creates runtime objects and stores them in `entry.runtime_data`.
- `async_unload_entry` unloads platforms and releases only resources owned by the integration.
- Never close Home Assistant-owned shared resources.

### Reauthentication

- Auth failures during setup or coordinator updates must raise `ConfigEntryAuthFailed`.
- Implement `async_step_reauth` linked to the existing entry to update credentials and revalidate.

## 12) Options flow

### Time overrides

- Options flow MUST support per-weekday overrides for operating times across all 7 days.
- Store overrides in `entry.options`.
- Default is no override, meaning provider or library-derived paid parking hours are used.
- Validate each day entry; if both start and end exist, enforce `end > start`.

### Auto-end reservation when free

- Add option `auto_end_reservation_when_free` as a boolean, default `false`.
- When enabled, automatically end an active reservation early if paid parking is currently not active according to computed `permit.zone_availability`.
- Scope this behavior to the single config entry only.
- Implement safeguards:
  - track reservation IDs already auto-ended or attempted
  - use cooldowns to avoid repeated attempts and log spam
  - never act when there is no active reservation

## 13) Runtime data & coordinator

Use a `DataUpdateCoordinator` with a conservative interval to fetch:

- selected permit and its `zone_validity`
- reservations
- favorites

Error handling:

- Temporary or network issues must raise `UpdateFailed`
- Auth issues must raise `ConfigEntryAuthFailed`

Runtime objects in `entry.runtime_data` should include:

- `pycityvisitorparking.Client`
- selected provider instance
- coordinator
- any derived state needed by entities, services, websocket handlers, or frontend support

### Frontend and websocket contract

- Treat `custom_components/city_visitor_parking/websocket_api.py`, `custom_components/city_visitor_parking/payloads.py`, and `custom_components/city_visitor_parking/frontend/src/types.ts` as one contract surface.
- When changing payload fields or semantics, update backend payload builders, websocket handlers, frontend TypeScript types, and related tests together.
- Frontend registration, generated assets, Lovelace resource synchronization, and websocket response shapes must remain compatible with runtime setup in `custom_components/city_visitor_parking/__init__.py`.

## 14) Entities

Entities are defined in `custom_components/city_visitor_parking/sensor.py`; the sensor keys are listed in `async_setup_entry` and in the `entity` section of `translations/en.json`. Those are the source of truth, not this file. All entities MUST:

- have a stable `unique_id`
- set `_attr_has_entity_name = True`
- use `translation_key`
- avoid PII in state and attributes

### Sensor rules

- Count sensors (active reservations, future reservations, favorites) MUST be integers with `SensorStateClass.MEASUREMENT` so Home Assistant records statistics and draws graphs.
- A permit can have several balances, at most one per kind: time (unit `MINUTE` or no unit), money (`EURO`) and times (`TIMES`). Each kind has its own sensor (`remaining_time_balance` in hours, `remaining_money_balance` in euros, `remaining_uses`), added when the permit first reports that kind and unavailable while it does not. The monetary sensor uses `TOTAL`, never `MEASUREMENT`; Home Assistant only allows `TOTAL` for monetary sensors. The single legacy sensor (unique ID suffix `remaining_time`) is moved to the sensor of the permit's primary balance at setup.
- Timestamp sensors use `SensorDeviceClass.TIMESTAMP` and have no `state_class`.
- Availability is derived from paid-only validity plus the user's weekday overrides. The state is `paid` or `free`.
- A new sensor MUST update `sensor.py`, both translation files, the entity tests, and the wiki entities/sensors page. Attribute names are part of the user-visible contract, so do not rename them silently.

### Stability requirements

- Avoid frequent state churn.
- Use `always_update=False` where possible.
- Only write state changes when values truly change.

### Multi-entry separation

- Create exactly one device per config entry.
- Attach all entities to that device using `device_info`.
- Use identifiers based on the entry identity.
- Derive each entity `unique_id` from `entry.unique_id` plus a fixed suffix.

## 15) Services

Home Assistant services are domain-wide, so routing is mandatory when multiple config entries exist.

### Routing rule

- Every service MUST target exactly one entry.
- The service schema MUST require `device_id` as the routing target.
- The handler MUST map `device_id` to the config entry and use that entry's runtime objects.

### Failure handling

- If `device_id` cannot be resolved, or the entry is not loaded:
  - raise `ServiceValidationError` using translation keys
- Never broadcast a service call across all entries.

### Service contract

- `custom_components/city_visitor_parking/services.yaml` and `services.py` are the source of truth for the available services; do not duplicate the list here or in other docs without a reason.
- Every service, including read-only response services, is domain-scoped and requires `device_id`.
- Every new or changed service MUST update `services.yaml`, both translation files, the services tests, and the wiki Services page that `README.md` links to.
- Read-only response services (for example `list_reservations` and `list_favorites`) may return raw license plates to the caller, because that data is the response. They MUST NOT log plates or put them in error messages.

### Validation rules

- `start_reservation` requires `start_time`, `end_time`, and `license_plate`
- `update_reservation` requires `reservation_id` and at least one changed field
- `end_reservation` requires `reservation_id`
- Validate time ordering when both times are present
- Invalid input must raise `ServiceValidationError`
- Operational failures must raise `HomeAssistantError`
- Never include PII in messages

### Fallback behavior

- If the library or provider does not support native reservation updates, only use a destructive fallback when enough information is present to do so safely.
- Never perform partial destructive fallback behavior without the required data.

## 16) Translations & i18n

- English is canonical.
- Dutch is required.
- Maintain:
  - `translations/en.json`
  - `translations/nl.json`

There is no `strings.json`; `translations/en.json` is the canonical source that hassfest validates.

Also keep frontend translation assets aligned where applicable.

Translate:

- config flow steps and errors
- options
- services fields and errors
- entity names
- frontend strings and editors where applicable

## 17) Diagnostics

- Implement diagnostics in `diagnostics.py`.
- Redact credentials, tokens, raw plates, and other sensitive fields.
- Include helpful non-PII troubleshooting data such as:
  - `provider_id`
  - municipality
  - polling interval
  - last update status
- Redact `permit_id`: some providers use the login code as permit id, and older entries may still store it. Whether the provider's permit matches the entry (`permit_matches_entry`) is enough to troubleshoot.

## 18) Testing policy

- Tests must not call real municipal services.
- Use pytest plus Home Assistant test helpers.
- Mock `pycityvisitorparking` and aiohttp.

Minimum expected coverage includes:

- config flow
- reauth flow
- options flow
- multi-entry behavior
- services routing and validation
- coordinator behavior
- entity behavior
- websocket API behavior
- diagnostics redaction
- translations parsing
- frontend contract behavior where backend payload shape matters

### Frontend-aware testing rule

If a backend change affects frontend payloads, websocket responses, config entry exposure, or translations used by the frontend, add or update the corresponding tests.

## 19) PR and labeling conventions

- Pull request titles MUST use a recognized conventional prefix.
- PRs are expected to end up with exactly one release category label set by PR labeling.
- Keep `.github/workflows/pr-labeling.yml` aligned with real title and label conventions.
- If a workflow change alters categorization behavior, update the documentation and PR expectations with it.

## 20) Documentation

Maintain these docs as part of the integration surface:

- `README.md`
- `README.nl.md`
- `MIGRATION.md`
- wiki pages when they are part of the maintained user or developer workflow
- release-policy documentation when behavior changes

README should cover:

- installation
- UI setup
- options
- services reference
- frontend expectations if relevant
- troubleshooting
- privacy notes

### README and the Marketplace

- From Home Assistant 2027.1, the Marketplace shows `README.<language>.md` matching the user's language and falls back to `README.md`. Older versions always show `README.md`. Keep `README.nl.md` aligned with `README.md` in structure and content; English stays canonical.
- Put GitHub-only content (install badges, language hints, install-only links) between `<!-- ha-marketplace:exclude-start -->` and `<!-- ha-marketplace:exclude-end -->` in every README; the Marketplace already has an install button.
- A section runs from a start marker to the next end marker, and to the end of the README without one: always close it. Markers inside code are text. To drop single list items without leaving a blank line (which makes the list loose), put the start marker at the end of the previous item and the end marker at the end of the last dropped item, as in the Documentation lists.
- Use absolute URLs for links that must work in the Marketplace; relative links to other repository files do not resolve there. Relative links are only acceptable inside excluded sections.
- `categories` in `manifest.json` is optional for custom integrations but the Marketplace catalog uses it. Keep it set.

MIGRATION.md should describe concrete steps to move the integration into Home Assistant Core.
