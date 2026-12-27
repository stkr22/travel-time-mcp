"""Distances on the sphere."""

import math

EARTH_RADIUS_M = 6_371_008.8
METERS_PER_DEGREE = math.radians(1) * EARTH_RADIUS_M


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the great-circle distance in meters."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    half_lat = math.sin((phi2 - phi1) / 2) ** 2
    half_lon = math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(half_lat + math.cos(phi1) * math.cos(phi2) * half_lon))


def meters_per_degree_lon(lat: float) -> float:
    """Return the length of one degree of longitude; floored so that boxes stay finite near the poles."""
    return METERS_PER_DEGREE * max(math.cos(math.radians(lat)), 0.01)


def bounding_box(lat: float, lon: float, radius_m: float) -> tuple[float, float, float, float]:
    """Return (min_lat, max_lat, min_lon, max_lon) around a circle. Does not wrap at the antimeridian."""
    dlat = radius_m / METERS_PER_DEGREE
    dlon = radius_m / meters_per_degree_lon(lat)
    return lat - dlat, lat + dlat, lon - dlon, lon + dlon
