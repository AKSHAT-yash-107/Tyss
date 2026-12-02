#!/usr/bin/env bash
set -euo pipefail

git -C /workspace apply --whitespace=nowarn - <<'__CODEFORGE_REFERENCE_PATCH__'
--- a/src/click/core.py
+++ b/src/click/core.py
@@ -2655,11 +2655,32 @@
         # Subclasses can override the public `type_cast_value`, so the internal sentinel
         # must not reach it. A missing value skips the call rather than passing `None`,
         # which `value_is_missing` would not detect.
+        had_value = value is not UNSET
         if value is UNSET:
             if self.multiple or self.nargs == -1:
                 value = ()
         else:
             value = self.type_cast_value(ctx, value)
+
+        if (
+            had_value
+            and isinstance(self, Option)
+            and self.multiple
+            and (self.min_count is not None or self.max_count is not None)
+        ):
+            occ_count = len(value)
+            if self.min_count is not None and occ_count < self.min_count:
+                raise BadParameter(
+                    f"Requires at least {self.min_count} occurrence(s), got {occ_count}.",
+                    ctx=ctx,
+                    param=self,
+                )
+            if self.max_count is not None and occ_count > self.max_count:
+                raise BadParameter(
+                    f"Allows at most {self.max_count} occurrence(s), got {occ_count}.",
+                    ctx=ctx,
+                    param=self,
+                )
 
         if self.required and self.value_is_missing(value):
             raise MissingParameter(ctx=ctx, param=self)
@@ -2979,6 +3000,8 @@
     show_default: bool | str | None
     show_choices: bool
     show_envvar: bool
+    min_count: int | None
+    max_count: int | None
 
     def __init__(
         self,
@@ -2999,6 +3022,8 @@
         show_choices: bool = True,
         show_envvar: bool = False,
         deprecated: bool | str = False,
+        min_count: int | None = None,
+        max_count: int | None = None,
         **attrs: t.Any,
     ) -> None:
         super().__init__(
@@ -3053,6 +3078,8 @@
         self.show_default = show_default
         self.show_choices = show_choices
         self.show_envvar = show_envvar
+        self.min_count = min_count
+        self.max_count = max_count
 
         # Phase 5: validate. Raises on illegal kwarg combinations.
         self._validate(prompt, deprecated)
@@ -3196,6 +3223,29 @@
                 raise TypeError("'count' is not valid with 'multiple'.")
             if self.is_flag:
                 raise TypeError("'count' is not valid with 'is_flag'.")
+        for bound_name, bound_val in (
+            ("min_count", self.min_count),
+            ("max_count", self.max_count),
+        ):
+            if bound_val is not None and (
+                isinstance(bound_val, bool) or not isinstance(bound_val, int)
+            ):
+                raise TypeError(
+                    f"'{bound_name}' must be an int or None, got "
+                    f"{type(bound_val).__name__}."
+                )
+        if (self.min_count is not None or self.max_count is not None) and not self.multiple:
+            raise TypeError("'min_count' and 'max_count' require 'multiple=True'.")
+        if self.min_count is not None and self.min_count < 0:
+            raise ValueError("'min_count' must be >= 0.")
+        if self.max_count is not None and self.max_count < 0:
+            raise ValueError("'max_count' must be >= 0.")
+        if (
+            self.min_count is not None
+            and self.max_count is not None
+            and self.min_count > self.max_count
+        ):
+            raise ValueError("'min_count' cannot be greater than 'max_count'.")
 
     def to_info_dict(self) -> dict[str, t.Any]:
         """
__CODEFORGE_REFERENCE_PATCH__
