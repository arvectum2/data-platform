# Temporary native DP compatibility candidate (SOURCE only)

Active native source ec6cac92fa42897df8a908f4b7c3d5a3d292febe
retains billing/usage routes, capabilities, metering and auth. Its current
selector is separate from the canonical development checkout. Canonical merged
258ec05f6b67494846082ef804c730d0069c9775 (tree 05708dc9) removed those
routes and other behavior, so its isolated candidate is NOT a drop-in native
upgrade. This branch is a compatibility backport from the historical ordinary
source ancestor only; do not merge it into current main or treat it as a release.

Copy only independently accepted structured export helpers/methods, two routes,
request/response schemas, conflict mapping and capability from c5024bf. The
SDK 0.5.0 source is exact; existing accepted SDK wheel can be reused separately.
The old internal `export_collection` and every existing mixin method remain
unchanged. The temporary independent `_export_page` implementation is intentional
compatibility duplication on the old base, not a new maintained canonical API.
Existing auth data plane is unchanged except exact GET contract, GET manifest
and POST batch permitted with consumer credentials; new route handlers require
consumer identity even with internal key. Existing ACL resolver/DB models and
billing/usage routes/service/middleware/classifier are untouched. New routes and
contract discovery do not emit existing billable usage events. Old 58 paths/66
method contracts remain byte-equivalent in semantic route manifest; +2 = 60/68.
No migration, provider, grant, new store, or production behavior is authorized.

Offline CP315.3: 83 tests each normal and optimized (synthetic HTTP, SDK,
old route census, v1, usage, billing, mixin); network and writes outside private
fixture denied. PostgreSQL cases are retained but not run on live DB. Pending
independent exact source review, actual disposable PostgreSQL 19 read-only
snapshot/ACL and billing compatibility tests, native dependency/update/rollback
admission. The existing WAL HOLD remains distinct. No production cutover.
