#!/usr/bin/env bash
set -euo pipefail

git -C "/workspace" apply --whitespace=nowarn - <<'__CODEFORGE_REFERENCE_PATCH__'
diff --git a/src/click/__init__.py b/src/click/__init__.py
index a34ab02..61f8c42 100644
--- a/src/click/__init__.py
+++ b/src/click/__init__.py
@@ -56,6 +56,7 @@ from .termui import unstyle as unstyle
 from .types import BOOL as BOOL
 from .types import Choice as Choice
 from .types import DateTime as DateTime
+from .types import Duration as Duration
 from .types import File as File
 from .types import FLOAT as FLOAT
 from .types import FloatRange as FloatRange
diff --git a/src/click/types.py b/src/click/types.py
index b6e98a9..c24828a 100644
--- a/src/click/types.py
+++ b/src/click/types.py
@@ -4,11 +4,13 @@ import abc
 import collections.abc as cabc
 import enum
 import os
+import re
 import stat
 import sys
 import typing as t
 import uuid
 from datetime import datetime
+from datetime import timedelta
 from gettext import gettext as _
 from gettext import ngettext
 
@@ -590,6 +592,221 @@ class DateTime(ParamType[datetime]):
         return "DateTime"
 
 
+_DURATION_UNIT_CANONICAL: dict[str, tuple[str, int]] = {
+    "w": ("w", 604_800_000_000),
+    "wk": ("w", 604_800_000_000),
+    "wks": ("w", 604_800_000_000),
+    "week": ("w", 604_800_000_000),
+    "weeks": ("w", 604_800_000_000),
+    "d": ("d", 86_400_000_000),
+    "day": ("d", 86_400_000_000),
+    "days": ("d", 86_400_000_000),
+    "h": ("h", 3_600_000_000),
+    "hr": ("h", 3_600_000_000),
+    "hrs": ("h", 3_600_000_000),
+    "hour": ("h", 3_600_000_000),
+    "hours": ("h", 3_600_000_000),
+    "m": ("m", 60_000_000),
+    "min": ("m", 60_000_000),
+    "mins": ("m", 60_000_000),
+    "minute": ("m", 60_000_000),
+    "minutes": ("m", 60_000_000),
+    "s": ("s", 1_000_000),
+    "sec": ("s", 1_000_000),
+    "secs": ("s", 1_000_000),
+    "second": ("s", 1_000_000),
+    "seconds": ("s", 1_000_000),
+    "ms": ("ms", 1_000),
+    "msec": ("ms", 1_000),
+    "msecs": ("ms", 1_000),
+    "millisecond": ("ms", 1_000),
+    "milliseconds": ("ms", 1_000),
+}
+_DURATION_BARE_RE = re.compile(r"^\+?([0-9]+(?:\.[0-9]*)?|\.[0-9]+)$")
+_DURATION_COMPOUND_RE = re.compile(
+    r"^(?:\+?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*[a-zA-Z]+)"
+    r"(?:\s*(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*[a-zA-Z]+)*$"
+)
+_DURATION_TOKEN_RE = re.compile(r"([0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*([a-zA-Z]+)")
+_MAX_DURATION_MICROSECONDS = (
+    timedelta.max.days * 86_400_000_000
+    + timedelta.max.seconds * 1_000_000
+    + timedelta.max.microseconds
+)
+
+
+class DurationInfoDict(ParamTypeInfoDict):
+    min: float | None
+    max: float | None
+    allow_zero: bool
+    default_unit: str | None
+
+
+class Duration(ParamType[timedelta]):
+    """Convert human-readable duration strings or ``datetime.timedelta``
+    values into non-negative ``datetime.timedelta`` objects.
+
+    :param min: Optional inclusive minimum duration (``timedelta`` or ``str``).
+    :param max: Optional inclusive maximum duration (``timedelta`` or ``str``).
+    :param allow_zero: Whether zero duration is accepted.
+    :param default_unit: Default unit alias for bare numeric inputs, or ``None``
+        to require explicit units.
+    """
+
+    name = "duration"
+
+    def __init__(
+        self,
+        min: timedelta | str | None = None,
+        max: timedelta | str | None = None,
+        allow_zero: bool = True,
+        default_unit: str | None = "s",
+    ) -> None:
+        if not isinstance(allow_zero, bool):
+            raise TypeError("'allow_zero' must be a bool.")
+        self.allow_zero = allow_zero
+
+        if default_unit is None:
+            self.default_unit: str | None = None
+        elif isinstance(default_unit, str):
+            unit_key = default_unit.strip().lower()
+            if unit_key not in _DURATION_UNIT_CANONICAL:
+                raise ValueError(f"Unknown default_unit {default_unit!r}.")
+            self.default_unit = _DURATION_UNIT_CANONICAL[unit_key][0]
+        else:
+            raise TypeError("'default_unit' must be a str or None.")
+
+        self.min = self._parse_bound(min, "min")
+        self.max = self._parse_bound(max, "max")
+
+        if self.min is not None and self.max is not None and self.min > self.max:
+            raise ValueError(
+                f"'min' ({self.min}) must not be greater than 'max' ({self.max})."
+            )
+
+    def _parse_bound(
+        self, bound: timedelta | str | None, field_name: str
+    ) -> timedelta | None:
+        if bound is None:
+            return None
+        if isinstance(bound, timedelta):
+            if bound < timedelta(0):
+                raise ValueError(f"'{field_name}' must not be negative.")
+            return bound
+        if isinstance(bound, str):
+            try:
+                return self._parse_duration_str(bound)
+            except ValueError as exc:
+                raise ValueError(f"Invalid '{field_name}' duration: {exc}") from exc
+        raise TypeError(
+            f"'{field_name}' must be a timedelta, str, or None,"
+            f" got {type(bound).__name__}."
+        )
+
+    @staticmethod
+    def _scaled_microseconds(
+        fraction_cls: type[t.Any], num_str: str, unit_us: int
+    ) -> t.Any:
+        int_part = num_str.partition(".")[0].lstrip("0")
+        if len(int_part) > 20:
+            raise ValueError("duration out of range")
+        return fraction_cls(num_str) * unit_us
+
+    def _parse_duration_str(self, raw: str) -> timedelta:
+        from fractions import Fraction
+
+        text = raw.strip()
+        if not text:
+            raise ValueError("empty duration string")
+
+        bare_match = _DURATION_BARE_RE.match(text)
+        if bare_match is not None:
+            if self.default_unit is None:
+                raise ValueError("missing unit in duration string")
+            unit_us = _DURATION_UNIT_CANONICAL[self.default_unit][1]
+            total_us = self._scaled_microseconds(Fraction, bare_match.group(1), unit_us)
+        elif _DURATION_COMPOUND_RE.match(text) is not None:
+            total_us = Fraction(0)
+            for num_str, unit_raw in _DURATION_TOKEN_RE.findall(text):
+                unit_key = unit_raw.lower()
+                if unit_key not in _DURATION_UNIT_CANONICAL:
+                    raise ValueError(f"unknown duration unit {unit_raw!r}")
+                unit_us = _DURATION_UNIT_CANONICAL[unit_key][1]
+                total_us += self._scaled_microseconds(Fraction, num_str, unit_us)
+                if total_us > _MAX_DURATION_MICROSECONDS + 1:
+                    raise ValueError("duration out of range")
+        else:
+            raise ValueError(f"invalid duration syntax {raw!r}")
+
+        rounded_us = round(total_us)
+        if rounded_us < 0 or rounded_us > _MAX_DURATION_MICROSECONDS:
+            raise ValueError("duration out of range")
+        return timedelta(microseconds=rounded_us)
+
+    def to_info_dict(self) -> DurationInfoDict:
+        return {
+            "min": self.min.total_seconds() if self.min is not None else None,
+            "max": self.max.total_seconds() if self.max is not None else None,
+            "allow_zero": self.allow_zero,
+            "default_unit": self.default_unit,
+            **super().to_info_dict(),
+        }
+
+    def convert(
+        self, value: t.Any, param: Parameter | None, ctx: Context | None
+    ) -> timedelta:
+        if isinstance(value, timedelta):
+            rv = value
+        elif isinstance(value, str):
+            try:
+                rv = self._parse_duration_str(value)
+            except ValueError:
+                self.fail(
+                    _("{value!r} is not a valid duration.").format(value=value),
+                    param,
+                    ctx,
+                )
+        else:
+            self.fail(
+                _("{value!r} is not a valid duration.").format(value=value),
+                param,
+                ctx,
+            )
+
+        if rv < timedelta(0):
+            self.fail(
+                _("{value!r} is not a valid non-negative duration.").format(value=value),
+                param,
+                ctx,
+            )
+
+        if not self.allow_zero and rv == timedelta(0):
+            self.fail(_("Duration must be greater than zero."), param, ctx)
+
+        if self.min is not None and rv < self.min:
+            self.fail(
+                _("Duration {value} is less than the minimum {min}.").format(
+                    value=rv, min=self.min
+                ),
+                param,
+                ctx,
+            )
+
+        if self.max is not None and rv > self.max:
+            self.fail(
+                _("Duration {value} is greater than the maximum {max}.").format(
+                    value=rv, max=self.max
+                ),
+                param,
+                ctx,
+            )
+
+        return rv
+
+    def __repr__(self) -> str:
+        return "Duration"
+
+
 class _NumberParamTypeBase(
     ParamType[_ValueT_co], t.Generic[_ValueT_contra, _ValueT_co]
 ):
__CODEFORGE_REFERENCE_PATCH__
