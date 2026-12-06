from django.db import models


class FuelStation(models.Model):
    """Deduplicated, geocoded US truckstop with retail fuel pricing."""

    opis_id = models.IntegerField(unique=True, db_index=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=120)
    state = models.CharField(max_length=10, db_index=True)
    rack_id = models.IntegerField(null=True, blank=True)
    retail_price = models.DecimalField(max_digits=8, decimal_places=5)
    latitude = models.FloatField()
    longitude = models.FloatField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['opis_id']
        indexes = [
            models.Index(fields=['state', 'city']),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state}) - ${self.retail_price}"


class CityCentroid(models.Model):
    """Offline US city/state centroid lookup for zero-API-call geocoding."""

    city = models.CharField(max_length=120)
    state = models.CharField(max_length=10)
    normalized_key = models.CharField(max_length=160, unique=True, db_index=True)
    latitude = models.FloatField()
    longitude = models.FloatField()

    class Meta:
        ordering = ['state', 'city']

    def __str__(self) -> str:
        return f"{self.city}, {self.state} ({self.latitude:.4f}, {self.longitude:.4f})"
