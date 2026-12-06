from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    """Validates start and finish location inputs for route optimization."""

    start = serializers.CharField(
        max_length=200,
        required=True,
        allow_blank=False,
        trim_whitespace=True,
    )
    finish = serializers.CharField(
        max_length=200,
        required=True,
        allow_blank=False,
        trim_whitespace=True,
    )
