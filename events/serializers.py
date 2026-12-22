from django.db import transaction
from django.db.models import F
from rest_framework import serializers

from events.models import Event, Reservation


class EventSerializer(serializers.ModelSerializer):
    seats_remaining = serializers.IntegerField(
        source="available_seats", read_only=True
    )
    is_sold_out = serializers.SerializerMethodField()
    reservations_count = serializers.SerializerMethodField()
    reservations = serializers.SerializerMethodField()

    class Meta:
        model = Event
        fields = [
            "id",
            "title",
            "venue",
            "date",
            "total_seats",
            "available_seats",
            "seats_remaining",
            "reservations",
            "reservations_count",
            "is_sold_out",
            "status",
        ]
        read_only_fields = ["id"]

    def get_reservations(self, obj):
        # Uses the prefetch cache from EventViewSet when available.
        qs = obj.reservations.all()
        return [
            {
                "id": r.id,
                "event": r.event_id,
                "attendee_name": r.attendee_name,
                "attendee_email": r.attendee_email,
                "seats_reserved": r.seats_reserved,
                "status": r.status,
                "created_at": r.created_at,
            }
            for r in qs
        ]

    def get_reservations_count(self, obj):
        if hasattr(obj, "confirmed_reservations_count"):
            return obj.confirmed_reservations_count
        return obj.reservations.filter(status=Reservation.Status.CONFIRMED).count()

    def get_is_sold_out(self, obj):
        return obj.available_seats <= 0

    def validate(self, attrs):
        total_seats = attrs.get(
            "total_seats",
            self.instance.total_seats if self.instance is not None else None,
        )
        available_seats = attrs.get(
            "available_seats",
            self.instance.available_seats if self.instance is not None else None,
        )

        if total_seats is not None and total_seats < 0:
            raise serializers.ValidationError(
                {"total_seats": "Total seats cannot be negative."}
            )

        if available_seats is not None and available_seats < 0:
            raise serializers.ValidationError(
                {"available_seats": "Available seats cannot be negative."}
            )

        if (
            total_seats is not None
            and available_seats is not None
            and available_seats > total_seats
        ):
            raise serializers.ValidationError(
                {"available_seats": "Available seats cannot exceed total seats."}
            )

        return attrs


class ReservationSerializer(serializers.ModelSerializer):
    event_title = serializers.CharField(source="event.title", read_only=True)

    class Meta:
        model = Reservation
        fields = [
            "id",
            "event",
            "event_title",
            "attendee_name",
            "attendee_email",
            "seats_reserved",
            "status",
            "created_at",
        ]
        read_only_fields = ["id", "created_at"]

    def validate_seats_reserved(self, value):
        if value < 1:
            raise serializers.ValidationError("At least 1 seat must be reserved.")
        return value

    def validate(self, attrs):
        event = attrs.get(
            "event",
            self.instance.event if self.instance is not None else None,
        )
        seats_reserved = attrs.get(
            "seats_reserved",
            self.instance.seats_reserved if self.instance is not None else None,
        )
        status = attrs.get(
            "status",
            self.instance.status if self.instance is not None else Reservation.Status.CONFIRMED,
        )

        # Fast-fail check for single-request clients; authoritative check happens
        # under a row lock inside create() to prevent race conditions.
        if (
            self.instance is None
            and event is not None
            and seats_reserved is not None
            and status == Reservation.Status.CONFIRMED
            and seats_reserved > event.available_seats
        ):
            raise serializers.ValidationError(
                {"seats_reserved": "Not enough available seats for this event."}
            )

        return attrs

    def create(self, validated_data):
        # Design note: Deduct available_seats and create the Reservation inside
        # create() so both writes stay in one place. Wrapping in
        # transaction.atomic() + select_for_update() prevents race conditions
        # under concurrent bookings.
        event = validated_data["event"]
        seats_reserved = validated_data["seats_reserved"]
        status = validated_data.get("status", Reservation.Status.CONFIRMED)

        with transaction.atomic():
            locked_event = Event.objects.select_for_update().get(pk=event.pk)

            if hasattr(Event, "Status") and locked_event.status != Event.Status.UPCOMING:
                raise serializers.ValidationError(
                    {"event": "Reservations are only allowed for upcoming events."}
                )

            if status == Reservation.Status.CONFIRMED:
                if locked_event.available_seats < seats_reserved:
                    raise serializers.ValidationError(
                        {"seats_reserved": "Not enough available seats for this event."}
                    )

                Event.objects.filter(pk=locked_event.pk).update(
                    available_seats=F("available_seats") - seats_reserved
                )

            reservation = Reservation.objects.create(
                event=locked_event,
                attendee_name=validated_data["attendee_name"],
                attendee_email=validated_data["attendee_email"],
                seats_reserved=seats_reserved,
                status=status,
            )

        return reservation