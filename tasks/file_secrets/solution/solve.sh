#!/usr/bin/env bash
set -euo pipefail

git -C "/workspace" apply --whitespace=nowarn - <<'__CODEFORGE_REFERENCE_PATCH__'
diff --git a/src/click/core.py b/src/click/core.py
index e4b6b57..0ff6283 100644
--- a/src/click/core.py
+++ b/src/click/core.py
@@ -2976,6 +2976,7 @@ class Option(Parameter):
 
     count: bool
     allow_from_autoenv: bool
+    allow_file_envvar: bool
     show_default: bool | str | None
     show_choices: bool
     show_envvar: bool
@@ -2993,6 +2994,7 @@ class Option(Parameter):
         multiple: bool = False,
         count: bool = False,
         allow_from_autoenv: bool = True,
+        allow_file_envvar: bool = False,
         type: types.ParamType[t.Any] | t.Any | None = None,
         help: str | None = None,
         hidden: bool = False,
@@ -3049,7 +3051,11 @@ class Option(Parameter):
         if count and self.default is UNSET:
             self.default = 0
 
+        if not isinstance(allow_file_envvar, bool):
+            raise TypeError("'allow_file_envvar' must be a bool.")
+
         self.allow_from_autoenv = allow_from_autoenv
+        self.allow_file_envvar = allow_file_envvar
         self.show_default = show_default
         self.show_choices = show_choices
         self.show_envvar = show_envvar
@@ -3552,16 +3558,96 @@ class Option(Parameter):
             **prompt_kwargs,
         )
 
+    def _candidate_envvar_names(self, ctx: Context) -> list[str]:
+        names: list[str] = []
+        if self.envvar:
+            if isinstance(self.envvar, str):
+                names.append(self.envvar)
+            else:
+                names.extend(self.envvar)
+
+        if self.allow_from_autoenv and ctx.auto_envvar_prefix is not None and self.name:
+            auto_name = f"{ctx.auto_envvar_prefix}_{self.name.upper()}"
+            if auto_name not in names:
+                names.append(auto_name)
+
+        return names
+
+    def _set_file_envvar_source(self, ctx: Context, envvar_name: str | None) -> None:
+        sources: dict[int, str] | None = getattr(ctx, "_file_envvar_sources", None)
+        if envvar_name is None:
+            if sources is not None:
+                sources.pop(id(self), None)
+            return
+        if sources is None:
+            sources = {}
+            ctx._file_envvar_sources = sources  # type: ignore[attr-defined]
+        sources[id(self)] = envvar_name
+
+    def _get_file_envvar_source(self, ctx: Context) -> str | None:
+        sources: dict[int, str] | None = getattr(ctx, "_file_envvar_sources", None)
+        if sources is None:
+            return None
+        return sources.get(id(self))
+
+    def _read_envvar_file(
+        self, ctx: Context, file_envvar: str, file_path: str
+    ) -> str | None:
+        try:
+            with open(file_path, "rb") as handle:
+                raw_bytes = handle.read()
+        except OSError:
+            if ctx.resilient_parsing:
+                return None
+            raise BadParameter(
+                _("Could not read file for environment variable {envvar!r}.").format(
+                    envvar=file_envvar
+                ),
+                ctx=ctx,
+                param=self,
+            ) from None
+
+        try:
+            text = raw_bytes.decode("utf-8", errors="strict")
+        except UnicodeDecodeError:
+            if ctx.resilient_parsing:
+                return None
+            raise BadParameter(
+                _("File for environment variable {envvar!r} must be valid UTF-8.").format(
+                    envvar=file_envvar
+                ),
+                ctx=ctx,
+                param=self,
+            ) from None
+
+        if text.endswith("\r\n"):
+            text = text[:-2]
+        elif text.endswith("\n"):
+            text = text[:-1]
+
+        if text == "":
+            if ctx.resilient_parsing:
+                return None
+            raise BadParameter(
+                _("File for environment variable {envvar!r} must not be empty.").format(
+                    envvar=file_envvar
+                ),
+                ctx=ctx,
+                param=self,
+            ) from None
+
+        return text
+
     def resolve_envvar_value(self, ctx: Context) -> str | None:
         """:class:`Option` resolves its environment variable the same way as
         :func:`Parameter.resolve_envvar_value`, but it also supports
-        :attr:`Context.auto_envvar_prefix`. If we could not find an environment from
-        the :attr:`envvar` property, we fallback on :attr:`Context.auto_envvar_prefix`
-        to build dynamiccaly the environment variable name using the
-        :python:`{ctx.auto_envvar_prefix}_{self.name.upper()}` template.
+        :attr:`Context.auto_envvar_prefix` and optional ``NAME_FILE`` resolution
+        when :attr:`allow_file_envvar` is enabled.
 
         :meta private:
         """
+        self._set_file_envvar_source(ctx, None)
+
         rv = super().resolve_envvar_value(ctx)
 
         if rv is not None:
@@ -3574,6 +3660,20 @@ class Option(Parameter):
             if rv:
                 return rv
 
+        if not self.allow_file_envvar:
+            return None
+
+        for base_name in self._candidate_envvar_names(ctx):
+            file_envvar = f"{base_name}_FILE"
+            file_path = os.environ.get(file_envvar)
+            if not file_path:
+                continue
+            file_value = self._read_envvar_file(ctx, file_envvar, file_path)
+            if file_value is None:
+                return None
+            self._set_file_envvar_source(ctx, file_envvar)
+            return file_value
+
         return None
 
     def value_from_envvar(self, ctx: Context) -> t.Any:
@@ -3678,8 +3778,30 @@ class Option(Parameter):
             value = self.prompt_for_value(ctx)
             source = ParameterSource.PROMPT
 
+        if source is not ParameterSource.ENVIRONMENT:
+            self._set_file_envvar_source(ctx, None)
+
         return value, source
 
+    def type_cast_value(self, ctx: Context, value: t.Any) -> t.Any:
+        file_envvar = self._get_file_envvar_source(ctx)
+        if file_envvar is None:
+            return super().type_cast_value(ctx, value)
+
+        try:
+            return super().type_cast_value(ctx, value)
+        except BadParameter as exc:
+            if ctx.resilient_parsing:
+                raise
+            raise BadParameter(
+                _("Invalid value from environment variable {envvar!r}.").format(
+                    envvar=file_envvar
+                ),
+                ctx=exc.ctx or ctx,
+                param=exc.param or self,
+                param_hint=exc.param_hint,
+            ) from None
+
     def process_value(self, ctx: Context, value: t.Any) -> t.Any:
         # process_value has to be overridden on Options in order to capture
         # `value == UNSET` cases before `type_cast_value()` gets called.
__CODEFORGE_REFERENCE_PATCH__
