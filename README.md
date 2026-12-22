# EventHub — Modifications, Fixes & Key Learnings

During finalization of the `eventhub` Django/DRF backend, the request-logging middleware, serialization layer, reservation concurrency controls, viewset actions, and test suite were stabilized so all 15 tests in `events` pass.

---

## Test Cases (`events/tests.py` — 15 Tests)

All 15 tests run in isolation against an ephemeral SQLite test database via `python.exe .\manage.py test events`.

### `RequestLoggingMiddlewareTests` (1 Test)

| # | Test Name | Setup / Request | Expected Outcome |
|---|---|---|---|
| 1 | `test_logs_before_and_after_view_runs` | Sends a request through the `MIDDLEWARE` pipeline captured with `self.assertLogs("events.middleware", level="INFO")` | Emits both the start log (`Started <METHOD> <path>`) and completion log (`<METHOD> <path> - <status> - <duration>s`) in order |

### `EventReservationAPITests` (14 Tests)

#### Event CRUD, Nested Data & Validation

| # | Test Name | Setup / Request | Expected Outcome |
|---|---|---|---|
| 2 | `test_list_events_includes_annotations_and_nested_reservations` | `GET /api/events/` with seeded `Indie Night` (confirmed + cancelled reservations) and `Django Talk` | Returns `200 OK` with `reservations_count` counting only `confirmed` reservations, nested `reservations`, and no N+1 query blowup |
| 3 | `test_retrieve_event_detail` | `GET /api/events/<id>/` | Returns `200 OK` with event fields, `seats_remaining`, `is_sold_out`, and nested reservations |
| 4 | `test_create_event_valid_lowercase_status` | `POST /api/events/` with valid payload and `status: "upcoming"` | Returns `201 Created` and persists the event with matching `total_seats` and `available_seats` |
| 5 | `test_create_event_rejects_uppercase_status_choice` | `POST /api/events/` with `status: "UPCOMING"` | Returns `400 Bad Request` with a `status` choice validation error |
| 6 | `test_create_event_rejects_available_seats_exceeding_total` | `POST /api/events/` with `available_seats > total_seats` | Returns `400 Bad Request` without creating an event |
| 7 | `test_patch_event_updates_fields_and_returns_attrs` | `PATCH /api/events/<id>/` (e.g., updating `status` to `"ongoing"`) | Returns `200 OK`; `validate()` returns `attrs` and updates only targeted fields |
| 8 | `test_put_event_replaces_record` | `PUT /api/events/<id>/` with full replacement payload | Returns `200 OK` and updates all writable fields |
| 9 | `test_delete_event_removes_record` | `DELETE /api/events/<id>/` | Returns `204 No Content`; subsequent `GET` returns `404 Not Found` |

#### Reservation Creation, Locking, Filtering & Cancellation

| # | Test Name | Setup / Request | Expected Outcome |
|---|---|---|---|
| 10 | `test_reservation_create_deducts_seats_and_filters_by_event` | `POST /api/reservations/` for `Django Talk` (`seats_reserved: 4`), then `GET /api/reservations/?event=<talk_id>` | Returns `201 Created`, atomically deducts `available_seats` via `select_for_update()` + `F()`, and filters list strictly to that event |
| 11 | `test_reservation_create_rejects_non_upcoming_event` | `POST /api/reservations/` targeting an event not in `"upcoming"` status | Returns `400 Bad Request` (`"Reservations are only allowed for upcoming events."`) with seats unchanged |
| 12 | `test_reservation_create_rejects_overbooking` | `POST /api/reservations/` requesting more seats than `available_seats` | Returns `400 Bad Request` and leaves `available_seats` untouched |
| 13 | `test_reservation_create_rejects_missing_event_pk` | `POST /api/reservations/` with a non-existent `event` ID | Returns `400 Bad Request` (`Invalid pk ... - object does not exist.`) |
| 14 | `test_cancel_reservation_refunds_seats_atomically` | `POST /api/reservations/<id>/cancel/` on a confirmed reservation | Returns `200 OK`, marks reservation `cancelled`, refunds `seats_reserved` via `F()`, and reflects updated counts after `refresh_from_db()` |
| 15 | `test_cancel_reservation_missing_id_returns_404` | `POST /api/reservations/999999/cancel/` | Returns `404 Not Found` via `get_object_or_404` without mutating any event seats |

## Summary of Modifications by File
### `events/models.py`

* **`Event.Status`**:
  * Confirmed `TextChoices` values are lowercase (`"upcoming"`, `"ongoing"`, `"completed"`, `"cancelled"`), so DRF choice validation and Postman payloads must use lowercase values rather than `"UPCOMING"`.

### `events/middleware.py`

* **`RequestLoggingMiddleware`**:
  * Uses `logging.getLogger(__name__)` (`events.middleware`) to emit `Started <METHOD> <path>` and `<METHOD> <path> - <status> - <duration>s` around `self.get_response(request)`.
  * Started `start_time` with `time.monotonic()` before logging the start line so request timing is accurate and monotonic.

### `eventhub/settings.py`

* **`LOGGING`**:
  * Configured a `console` `StreamHandler` with a timestamped formatter (`[{asctime}] {levelname} {name}: {message}`), `disable_existing_loggers: False`, and explicit `events` / `events.middleware` loggers (`propagate: False`) so middleware logs stand out from `django.server` output.
* **`MIDDLEWARE`**:
  * Kept `events.middleware.RequestLoggingMiddleware` registered so every request that reaches the middleware stack logs start/finish timing.

### `events/serializers.py`

* **`EventSerializer`**:
  * Added `reservations_count` (`SerializerMethodField`) and included it in `Meta.fields`, counting confirmed reservations (preferring `confirmed_reservations_count` when annotated by the queryset).
  * Added nested `reservations` serialization and included it in `Meta.fields` so event list responses expose nested reservation data.
  * Kept `seats_remaining` and `is_sold_out`, and ensured `EventSerializer.validate()` returns `attrs` after validating `total_seats` and `available_seats` (including partial `PATCH` updates).
* **`ReservationSerializer`**:
  * Preserved `event_title`, `attendee_email`, `seats_reserved`, and `status` handling.
  * Kept `validate_seats_reserved()` and a fast-fail `validate()` seat check, while making `create()` the single authoritative write path.
  * Wrapped `create()` in `transaction.atomic()` with `Event.objects.select_for_update().get(pk=event.pk)`, re-checked event status and seat availability under the lock, decremented `available_seats` with `F("available_seats") - seats_reserved`, and created the `Reservation` together.

### `events/views.py`

* **`EventViewSet`**:
  * Annotated `confirmed_reservations_count` using `Count("reservations", filter=Q(reservations__status=Reservation.Status.CONFIRMED))` alongside `prefetch_related("reservations")` to avoid N+1 queries.
* **`ReservationViewSet`**:
  * Removed duplicate seat deduction and the invalid `serializer.ValidationError` call from `perform_create()`, delegating atomic creation to `ReservationSerializer.create()`.
  * Updated `cancel()` to use `get_object_or_404` with `select_for_update(of=("self",))`, refund seats via `F()` arithmetic, and refresh the instance before serializing.

### `events/tests.py`

* Removed the unused `from events.middleware import RequestLoggingMiddleware` import so tests rely on the `MIDDLEWARE` pipeline and `self.assertLogs("events.middleware", level="INFO")`.
* Verified `RequestLoggingMiddlewareTests` is defined at module level and removed the duplicate indented test block inside `EventReservationAPITests`.
* Confirmed `EventReservationAPITests` assertions align with confirmed-only `reservations_count`, nested `reservations`, and `refresh_from_db()` after seat deductions.

---

## Fixes & Issues Resolved (19-Item Checklist)

1. **Unconfigured Django settings in quick inspection**: Initialized `DJANGO_SETTINGS_MODULE` and `django.setup()` (or used `Select-String`) when inspecting `events/tests.py`.
2. **Missing `RequestLoggingMiddlewareTests` discovery**: Added/confirmed the standalone `TestCase` class at column 0 in `events/tests.py`.
3. **Duplicate test block inside `EventReservationAPITests`**: Removed the stray indented `setUpTestData` / `test_logs_before_and_after_view_runs` block.
4. **Unused middleware import in `tests.py`**: Removed `from events.middleware import RequestLoggingMiddleware`.
5. **TOCTOU / race-condition risk on bookings**: Moved authoritative locking into `ReservationSerializer.create()` using `transaction.atomic()` and `select_for_update()`.
6. **Non-atomic seat updates**: Replaced read-modify-write seat decrements and refunds with `F()` expressions.
7. **Missing `reservations_count` in `EventSerializer`**: Re-added the computed field so `KeyError: 'reservations_count'` was resolved.
8. **Undeclared `reservations_count` in `Meta.fields`**: Added `"reservations_count"` to `EventSerializer.Meta.fields` to clear DRF's `AssertionError` and `500` responses.
9. **Cancelled reservations inflating `reservations_count`**: Filtered counts to `Reservation.Status.CONFIRMED` (matching `2 != 1` test expectations).
10. **Double seat deduction on reservation create**: Removed the redundant deduction in `ReservationViewSet.perform_create()` that caused `2 != 6` on `self.talk`.
11. **Invalid exception reference in `perform_create()`**: Removed `serializer.ValidationError` in favor of serializer-level validation.
12. **N+1 count queries on event listings**: Added queryset annotation for `confirmed_reservations_count` in `EventViewSet`.
13. **Missing `reservations` key in event list responses**: Exposed nested `reservations` on `EventSerializer` to fix `KeyError: 'reservations'`.
14. **Unhandled missing IDs & lock scoping in `cancel()`**: Switched to `get_object_or_404`, `select_for_update(of=("self",))`, and `refresh_from_db()`.
15. **Missing `return attrs` in `EventSerializer.validate()`**: Returned `attrs` at the end of validation so `validated_data` is never `None`.
16. **Unapplied migrations on dev SQLite DB (`OperationalError: no such table: events_event`)**: Ran `python.exe .\manage.py migrate` and verified `[X]` status across `admin`, `auth`, `contenttypes`, `events`, and `sessions`.
17. **Postman raw JSON parse error on `{{eventId}}`**: Replaced uninterpolated `{{eventId}}` inside `POST /api/reservations/` JSON with numeric IDs and verified prerequisite event rows exist before booking.
18. **Choice validation failure on `"UPCOMING"`**: Matched `POST /api/events/` payloads to `Event.Status` lowercase values (`"upcoming"`, `"ongoing"`, `"completed"`, `"cancelled"`), and noted reservation creation requires an upcoming event.
19. **Missing formatted middleware console logs**: Added `events.middleware` logger configuration and a formatter to `LOGGING` in `settings.py`, restarted `runserver`, and confirmed start/finish timing lines appear in the terminal.
---

## How It Was Done (Workflow)

* **Reproduce & isolate**: Ran targeted commands (`manage.py test events.tests.RequestLoggingMiddlewareTests...`, `Select-String`, and full `manage.py test events`) to separate import/discovery errors from serializer and fixture mismatches.
* **Single source of truth**: Consolidated seat validation, row locking, and `F()` deduction into `ReservationSerializer.create()`, keeping `perform_create()` thin.
* **Align contracts end-to-end**: Matched `EventSerializer` fields and annotations with `EventViewSet` querysets and `EventReservationAPITests` expectations, then re-ran the full 15-test suite after each edit.
* **Verify dev DB & API tooling**: Checked migration state with `showmigrations`, applied migrations with `migrate`, exported `eventhub.postman_collection.json`, and re-checked `http://localhost:8000/api/events/`.

---

## Key Learnings

* **Atomicity != Concurrency Control**: `transaction.atomic()` guarantees rollback on failure, while `select_for_update()` + `F()` + database constraints prevent overselling under concurrent writes.
* **Keep mutations in one layer**: Splitting seat deductions across `validate()`, `create()`, and `perform_create()` creates subtle double-deduction bugs that surface as off-by-one/off-by-N test failures.
* **Serializer & queryset contracts must stay in sync**: Declaring a `SerializerMethodField` without listing it in `Meta.fields` fails at runtime, and prefetching/annotating in the viewset avoids N+1 queries.
* **Test DBs != Dev DBs**: `manage.py test` creates and migrates an ephemeral test database automatically, so a green test run does not guarantee `runserver` has applied migrations to `db.sqlite3`.
* **Test hygiene matters**: Duplicate blocks, stale `setUpTestData` assumptions, and missing `refresh_from_db()` calls obscure real regressions; always finish with a full suite run.
* **Choice values & raw JSON variables**: Always check `TextChoices` stored values (lowercase vs. uppercase) and avoid unquoted template tokens inside JSON bodies.
* **Explicit logger routing**: Configure `LOGGING` with `events.middleware` and a formatter (and restart `runserver`) so custom middleware entries are clearly separated from `django.server` access lines.