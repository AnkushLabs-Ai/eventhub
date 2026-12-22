from django.db import transaction
from django.db.models import Count, F, Q
from django.shortcuts import get_object_or_404
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from events.models import Event, Reservation
from events.serializers import EventSerializer, ReservationSerializer


class EventViewSet(viewsets.ModelViewSet):
    serializer_class = EventSerializer
    queryset = (
        Event.objects.prefetch_related("reservations")
        .annotate(
            confirmed_reservations_count=Count(
                "reservations",
                filter=Q(reservations__status=Reservation.Status.CONFIRMED),
            )
        )
        .all()
    )

    @action(detail=True, methods=["get"])
    def reservations(self, request, pk=None):
        """List all reservations for a single event via the reverse relation."""
        event = self.get_object()
        qs = event.reservations.select_related("event").all()
        serializer = ReservationSerializer(qs, many=True)
        return Response(serializer.data)


class ReservationViewSet(viewsets.ModelViewSet):
    serializer_class = ReservationSerializer
    queryset = Reservation.objects.select_related("event").all()

    def get_queryset(self):
        queryset = super().get_queryset()
        event_id = self.request.query_params.get("event")
        if event_id:
            queryset = queryset.filter(event_id=event_id)
        return queryset

    def perform_create(self, serializer):
        # Seat validation, locking, deduction, and Reservation creation happen
        # atomically inside ReservationSerializer.create().
        serializer.save()

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        """Cancel a confirmed reservation and refund its seats atomically."""
        with transaction.atomic():
            reservation = get_object_or_404(
                Reservation.objects.select_for_update(of=("self",)),
                pk=pk,
            )
            if reservation.status == Reservation.Status.CANCELLED:
                return Response(
                    {"detail": "Reservation is already cancelled."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            reservation.status = Reservation.Status.CANCELLED
            reservation.save(update_fields=["status"])

            Event.objects.filter(pk=reservation.event_id).update(
                available_seats=F("available_seats") + reservation.seats_reserved
            )
            reservation.refresh_from_db()

        serializer = self.get_serializer(reservation)
        return Response(serializer.data)