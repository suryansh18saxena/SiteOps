"""Dashboard (de)serialization. widgets/layouts are arbitrary JSON from the browser,
so they're checked for shape and bounded in size before they're stored."""

from __future__ import annotations

import json
from typing import Any

from rest_framework import serializers

from .models import Dashboard

MAX_WIDGETS = 50
MAX_JSON_BYTES = 64 * 1024
MAX_ID_CHARS = 64
MAX_BREAKPOINT_CHARS = 64
MAX_GRID_VALUE = 1000
GRID_KEYS = ("x", "y", "w", "h")


def _json_size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _short_string(value: Any, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit


def validate_widgets(value: Any) -> list:
    if not isinstance(value, list):
        raise serializers.ValidationError("Must be a list of widgets.")
    if len(value) > MAX_WIDGETS:
        raise serializers.ValidationError(f"At most {MAX_WIDGETS} widgets.")
    for index, widget in enumerate(value):
        if not isinstance(widget, dict):
            raise serializers.ValidationError(f"Widget {index} must be an object.")
        if not _short_string(widget.get("id"), MAX_ID_CHARS):
            raise serializers.ValidationError(f"Widget {index}: 'id' must be a string of 1-{MAX_ID_CHARS} chars.")
        if not _short_string(widget.get("type"), MAX_ID_CHARS):
            raise serializers.ValidationError(f"Widget {index}: 'type' must be a string of 1-{MAX_ID_CHARS} chars.")
        if "config" in widget and not isinstance(widget["config"], dict):
            raise serializers.ValidationError(f"Widget {index}: 'config' must be an object.")
    if _json_size(value) > MAX_JSON_BYTES:
        raise serializers.ValidationError(f"Widgets JSON must be at most {MAX_JSON_BYTES} bytes.")
    return value


def _grid_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_GRID_VALUE


def validate_layouts(value: Any) -> dict:
    if not isinstance(value, dict):
        raise serializers.ValidationError("Must be an object of breakpoint -> layout items.")
    for breakpoint, items in value.items():
        if not _short_string(breakpoint, MAX_BREAKPOINT_CHARS):
            raise serializers.ValidationError(f"Breakpoint names must be 1-{MAX_BREAKPOINT_CHARS} chars.")
        if not isinstance(items, list):
            raise serializers.ValidationError(f"Layout '{breakpoint}' must be a list.")
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise serializers.ValidationError(f"Layout '{breakpoint}' item {index} must be an object.")
            if not _short_string(item.get("i"), MAX_ID_CHARS):
                raise serializers.ValidationError(
                    f"Layout '{breakpoint}' item {index}: 'i' must be a string of 1-{MAX_ID_CHARS} chars."
                )
            for key in GRID_KEYS:
                if not _grid_int(item.get(key)):
                    raise serializers.ValidationError(
                        f"Layout '{breakpoint}' item {index}: '{key}' must be an integer 0-{MAX_GRID_VALUE}."
                    )
    if _json_size(value) > MAX_JSON_BYTES:
        raise serializers.ValidationError(f"Layouts JSON must be at most {MAX_JSON_BYTES} bytes.")
    return value


class DashboardSerializer(serializers.ModelSerializer):
    widgets = serializers.JSONField(required=False)
    layouts = serializers.JSONField(required=False)

    class Meta:
        model = Dashboard
        fields = ["id", "name", "is_default", "widgets", "layouts", "updated_at"]
        read_only_fields = ["id", "updated_at"]

    def validate_name(self, value: str) -> str:
        value = value.strip()
        if not value:
            raise serializers.ValidationError("This field may not be blank.")
        return value

    def validate_widgets(self, value: Any) -> list:
        return validate_widgets(value)

    def validate_layouts(self, value: Any) -> dict:
        return validate_layouts(value)
