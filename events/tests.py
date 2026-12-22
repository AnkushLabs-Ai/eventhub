from django.test import TestCase
from datetime import date

from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.test import TestCase

from events.models import Event, Reservation

from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

# Create your tests here.

class EventReservationRelationshipTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.concert = Event.objects.create(
            title="Indie Night",
            venue="City Hall",
            date=date(2027, 2, 14),
            total_seats=100,
            available_seats=100,
            status=Event.Status.UPCOMING,
        )
        cls.talk = Event.objects.create(
            title="Django Talk",
            venue="Tech Hub",
            date=date(2027, 3, 10),
            total_seats=50,
            available_seats=50,
            status=Event.Status.UPCOMING,
        )

        cls.res_aarav = Reservation.objects.create(
            event=cls.concert,
            attendee_name="Aarav Sharma",
            attendee_email="aarav@gmail.com",
            seats_reserved=2,
            status=Reservation.Status.CONFIRMED,
        )
        cls.res_meera = cls.concert.reservations.create(
            attendee_name="Meera Nair",
            attendee_email="meera@gmail.com",
            seats_reserved=4,
            status=Reservation.Status.CONFIRMED,
        )
        cls.res_cancelled = Reservation.objects.create(
            event=cls.concert,
            attendee_name="Rohan Verma",
            attendee_email="rohan@gmail.com",
            seats_reserved=3,
            status=Reservation.Status.CANCELLED,
        )

    def test_creation_and_reverse_relation(self):
        self.assertEqual(self.concert.reservations.count(), 3)
        self.assertEqual(self.talk.reservations.count(), 0)
        self.assertEqual(self.res_aarav.event, self.concert)
        self.assertEqual(self.res_aarav.event_id, self.concert.id)
        self.assertIn(self.res_meera, self.concert.reservations.all())

    def test_filtering_and_aggregation(self):
        confirmed = self.concert.reservations.filter(
            status=Reservation.Status.CONFIRMED
        )
        self.assertQuerySetEqual(
            confirmed.order_by("id"),
            [self.res_aarav, self.res_meera],
        )

        # Double-underscore lookup from Reservation -> Event
        by_venue = Reservation.objects.filter(event__venue="City Hall")
        self.assertEqual(by_venue.count(), 3)

        # Reverse filter + distinct on Event
        events_with_confirmed = Event.objects.filter(
            reservations__status=Reservation.Status.CONFIRMED
        ).distinct()
        self.assertEqual(list(events_with_confirmed), [self.concert])

        # Annotate confirmed reservation counts across events
        annotated = {
            ev.id: ev.confirmed_count
            for ev in Event.objects.annotate(
                confirmed_count=Count(
                    "reservations",
                    filter=Q(reservations__status=Reservation.Status.CONFIRMED),
                )
            )
        }
        self.assertEqual(annotated[self.concert.id], 2)
        self.assertEqual(annotated[self.talk.id], 0)

        # Aggregate active seats reserved
        active_seats = self.concert.reservations.exclude(
            status=Reservation.Status.CANCELLED
        ).aggregate(total=Sum("seats_reserved"))["total"]
        self.assertEqual(active_seats, 6)

    def test_prefetch_related_and_select_related(self):
        # prefetch_related: 1 query for events + 1 query for all reservations
        with self.assertNumQueries(2):
            events = list(Event.objects.prefetch_related("reservations"))
            grouped = {
                ev.id: [r.attendee_name for r in ev.reservations.all()]
                for ev in events
            }

        self.assertEqual(
            grouped[self.concert.id],
            ["Rohan Verma", "Meera Nair", "Aarav Sharma"],  # ordering = ['-created_at']
        )
        self.assertEqual(grouped[self.talk.id], [])

        # select_related: 1 JOIN query for reservations + parent events
        with self.assertNumQueries(1):
            pairs = [
                (r.attendee_name, r.event.title)
                for r in Reservation.objects.select_related("event")
            ]
        self.assertEqual(len(pairs), 3)

    def test_cascade_delete_removes_reservations(self):
        reservation_ids = [self.res_aarav.id, self.res_meera.id, self.res_cancelled.id]

        self.concert.delete()

        self.assertFalse(Event.objects.filter(id=self.concert.id).exists())
        self.assertFalse(Reservation.objects.filter(id__in=reservation_ids).exists())
        # Unrelated event and its reservations remain untouched
        self.assertTrue(Event.objects.filter(id=self.talk.id).exists())

    def test_check_constraint_rejects_zero_seats_reserved(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Reservation.objects.create(
                    event=self.talk,
                    attendee_name="Zero Seat",
                    attendee_email="zero@example.com",
                    seats_reserved=0,
                )

class EventReservationAPITests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.concert = Event.objects.create(
            title="Indie Night",
            venue="City Hall",
            date=date(2027, 2, 14),
            total_seats=100,
            available_seats=94,
            status=Event.Status.UPCOMING,
        )
        cls.talk = Event.objects.create(
            title="Django Talk",
            venue="Tech Hub",
            date=date(2027, 3, 10),
            total_seats=10,
            available_seats=10,
            status=Event.Status.UPCOMING,
        )

        cls.res_confirmed = Reservation.objects.create(
            event=cls.concert,
            attendee_name="Aarav Sharma",
            attendee_email="aarav@example.com",
            seats_reserved=6,
            status=Reservation.Status.CONFIRMED,
        )
        cls.res_cancelled = Reservation.objects.create(
            event=cls.concert,
            attendee_name="Rohan Verma",
            attendee_email="rohan@example.com",
            seats_reserved=3,
            status=Reservation.Status.CANCELLED,
        )

    def test_event_list_includes_computed_count_and_nested_reservations(self):
        url = reverse("event-list")
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        events_by_id = {item["id"]: item for item in response.data}

        concert_data = events_by_id[self.concert.id]
        # Only confirmed reservations count toward reservations_count
        self.assertEqual(concert_data["reservations_count"], 1)
        self.assertEqual(len(concert_data["reservations"]), 2)
        self.assertEqual(
            {r["attendee_name"] for r in concert_data["reservations"]},
            {"Aarav Sharma", "Rohan Verma"},
        )

    def test_event_nested_reservations_action(self):
        url = reverse("event-reservations", kwargs={"pk": self.concert.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 2)
        self.assertTrue(all(r["event"] == self.concert.id for r in response.data))

    def test_event_validation_rejects_available_seats_above_total(self):
        url = reverse("event-list")
        payload = {
            "title": "Invalid Event",
            "venue": "Hall A",
            "date": "2027-04-01",
            "total_seats": 50,
            "available_seats": 75,
            "status": Event.Status.UPCOMING,
        }
        response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("available_seats", response.data)

    def test_event_partial_update_keeps_seat_validation_safe(self):
        url = reverse("event-detail", kwargs={"pk": self.talk.pk})
        response = self.client.patch(
            url,
            {"status": Event.Status.ONGOING},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], Event.Status.ONGOING)

    def test_reservation_create_deducts_seats_and_filters_by_event(self):
        url = reverse("reservation-list")
        payload = {
            "event": self.talk.id,
            "attendee_name": "Meera Nair",
            "attendee_email": "meera@example.com",
            "seats_reserved": 4,
            "status": Reservation.Status.CONFIRMED,
        }
        response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.talk.refresh_from_db()
        self.assertEqual(self.talk.available_seats, 6)

        filtered = self.client.get(f"{url}?event={self.talk.id}")
        self.assertEqual(filtered.status_code, status.HTTP_200_OK)
        self.assertEqual(len(filtered.data), 1)
        self.assertEqual(filtered.data[0]["event_title"], "Django Talk")

    def test_reservation_create_rejects_overbooking(self):
        url = reverse("reservation-list")
        payload = {
            "event": self.talk.id,
            "attendee_name": "Overflow User",
            "attendee_email": "overflow@example.com",
            "seats_reserved": 11,
            "status": Reservation.Status.CONFIRMED,
        }
        response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.talk.refresh_from_db()
        self.assertEqual(self.talk.available_seats, 10)

    def test_reservation_cancel_refunds_seats_atomically(self):
        url = reverse("reservation-cancel", kwargs={"pk": self.res_confirmed.pk})
        response = self.client.post(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], Reservation.Status.CANCELLED)

        self.res_confirmed.refresh_from_db()
        self.concert.refresh_from_db()
        self.assertEqual(self.res_confirmed.status, Reservation.Status.CANCELLED)
        self.assertEqual(self.concert.available_seats, 100)

    def test_reservation_cancel_twice_returns_400_without_double_refund(self):
        url = reverse("reservation-cancel", kwargs={"pk": self.res_cancelled.pk})
        response = self.client.post(url)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.concert.refresh_from_db()
        self.assertEqual(self.concert.available_seats, 94)

        class RequestLoggingMiddlewareTests(TestCase):
            @classmethod
            def setUpTestData(cls):
                cls.concert = Event.objects.create(
                title="Indie Night",
                venue="City Hall",
                date=date(2027, 2, 14),
                total_seats=100,
                available_seats=100,
                status=Event.Status.UPCOMING,
        )

    def test_logs_before_and_after_view_runs(self):
        url = reverse("event-list")

        with self.assertLogs("events.middleware", level="INFO") as captured:
            response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(captured.output), 2)

        start_log, finish_log = captured.output
        self.assertIn(f"Started GET {url}", start_log)
        self.assertRegex(finish_log, rf"GET {url} - 200 - \d+\.\d+s")

class RequestLoggingMiddlewareTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.concert = Event.objects.create(
            title="Indie Night",
            venue="City Hall",
            date=date(2027, 2, 14),
            total_seats=100,
            available_seats=100,
            status=Event.Status.UPCOMING,
        )

    def test_logs_before_and_after_view_runs(self):
        url = reverse("event-list")

        with self.assertLogs("events.middleware", level="INFO") as captured:
            response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(captured.output), 2)

        start_log, finish_log = captured.output
        self.assertIn(f"Started GET {url}", start_log)
        self.assertRegex(finish_log, rf"GET {url} - 200 - \d+\.\d+s")