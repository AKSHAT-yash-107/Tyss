#!/usr/bin/env bash
set -euo pipefail

git -C /workspace apply --whitespace=nowarn - <<'__CODEFORGE_REFERENCE_PATCH__'
--- a/src/click/core.py
+++ b/src/click/core.py
@@ -515,6 +515,7 @@
         # tie-break feature-switch groups where multiple options share a parameter name
         # and both fall back to their default value.
         self._param_default_explicit = {}
+        self._deprecated_aliases_used: dict[Parameter, list[str]] = {}
         self._exit_stack = ExitStack()
 
     @property
@@ -1368,6 +1369,7 @@
         if not args and self.no_args_is_help and not ctx.resilient_parsing:
             raise NoArgsIsHelpError(ctx)
 
+        ctx._deprecated_aliases_used = {}
         parser = self.make_parser(ctx)
         opts, args, param_order = parser.parse_args(args=args)
 
@@ -2790,6 +2792,21 @@
             # option loses a feature-switch group.
             ctx.set_parameter_source(self.name, source)
 
+            alias_used = ctx._deprecated_aliases_used.get(self, ())
+            if (
+                alias_used
+                and source == ParameterSource.COMMANDLINE
+                and not ctx.resilient_parsing
+                and isinstance(self, Option)
+            ):
+                canonical = self._canonical_option_name()
+                for alias in alias_used:
+                    alias_message = _(
+                        "DeprecationWarning: Option {alias!r} is deprecated;"
+                        " use {canonical!r} instead."
+                    ).format(alias=alias, canonical=canonical)
+                    echo(style(alias_message, fg="red"), err=True)
+
             # Display a deprecation warning if necessary.
             if (
                 self.deprecated
@@ -2979,6 +2996,7 @@
     show_default: bool | str | None
     show_choices: bool
     show_envvar: bool
+    deprecated_alias: list[str]
 
     def __init__(
         self,
@@ -2999,6 +3017,7 @@
         show_choices: bool = True,
         show_envvar: bool = False,
         deprecated: bool | str = False,
+        deprecated_alias: cabc.Sequence[str] | None = None,
         **attrs: t.Any,
     ) -> None:
         super().__init__(
@@ -3053,6 +3072,7 @@
         self.show_default = show_default
         self.show_choices = show_choices
         self.show_envvar = show_envvar
+        self.deprecated_alias = self._normalize_deprecated_aliases(deprecated_alias)
 
         # Phase 5: validate. Raises on illegal kwarg combinations.
         self._validate(prompt, deprecated)
@@ -3174,6 +3194,56 @@
             # :data:`UNSET` sentinel.
             return self.flag_activation_value
         return value
+
+    def _normalize_deprecated_aliases(
+        self, deprecated_alias: cabc.Sequence[str] | None
+    ) -> list[str]:
+        if deprecated_alias is None:
+            return []
+        if isinstance(deprecated_alias, (str, bytes)) or not isinstance(
+            deprecated_alias, cabc.Sequence
+        ):
+            raise TypeError(
+                "'deprecated_alias' must be a sequence of option strings, not "
+                f"{type(deprecated_alias).__name__}."
+            )
+        canonical = set(self.opts) | set(self.secondary_opts)
+        seen: set[str] = set()
+        aliases: list[str] = []
+        for item in deprecated_alias:
+            if not isinstance(item, str):
+                raise TypeError(
+                    "Each deprecated alias must be a str, not "
+                    f"{type(item).__name__}."
+                )
+            split_char = ";" if item[:1] == "/" else "/"
+            if not item or any(ch.isspace() for ch in item) or split_char in item:
+                raise ValueError(
+                    f"Invalid deprecated alias {item!r}; expected a single option flag."
+                )
+            prefix, body = _split_opt(item)
+            if not prefix or not body:
+                raise ValueError(
+                    f"Invalid deprecated alias {item!r}; missing option prefix."
+                )
+            if item in canonical:
+                raise ValueError(
+                    f"Deprecated alias {item!r} conflicts with canonical option flags."
+                )
+            if item not in seen:
+                seen.add(item)
+                aliases.append(item)
+        return aliases
+
+    def _canonical_option_name(self) -> str:
+        for opt in self.opts:
+            if opt.startswith("--"):
+                return opt
+        if self.opts:
+            return self.opts[0]
+        if self.secondary_opts:
+            return self.secondary_opts[0]
+        return self.name or ""
 
     def _validate(self, prompt: bool | str, deprecated: bool | str) -> None:
         """Raise :class:`TypeError` / :class:`ValueError` on illegal kwarg combinations.
@@ -3364,6 +3434,26 @@
                 nargs=self.nargs,
             )
 
+        if self.deprecated_alias:
+            if self.is_flag:
+                parser.add_option(
+                    obj=self,
+                    opts=self.deprecated_alias,
+                    dest=self.name,
+                    action=action,
+                    const=self.flag_activation_value,
+                    deprecated_alias=True,
+                )
+            else:
+                parser.add_option(
+                    obj=self,
+                    opts=self.deprecated_alias,
+                    dest=self.name,
+                    action=action,
+                    nargs=self.nargs,
+                    deprecated_alias=True,
+                )
+
     def get_help_spec(self, ctx: Context) -> str:
         """Returns the left column of the option's help record: its spellings
         and metavar, like ``-v, --verbose`` or ``-c, --config TEXT``.
--- a/src/click/parser.py
+++ b/src/click/parser.py
@@ -133,6 +133,8 @@
         action: str | None = None,
         nargs: int = 1,
         const: t.Any | None = None,
+        deprecated_alias: bool = False,
+        alias_names: cabc.Mapping[str, str] | None = None,
     ):
         self._short_opts = []
         self._long_opts = []
@@ -161,12 +163,16 @@
         self.nargs = nargs
         self.const = const
         self.obj = obj
+        self.deprecated_alias = deprecated_alias
+        self.alias_names = dict(alias_names) if alias_names else {}
 
     @property
     def takes_value(self) -> bool:
         return self.action in ("store", "append")
 
-    def process(self, value: t.Any, state: _ParsingState) -> None:
+    def process(
+        self, value: t.Any, state: _ParsingState, matched_opt: str | None = None
+    ) -> None:
         if self.action == "store":
             state.opts[self.dest] = value  # type: ignore
         elif self.action == "store_const":
@@ -179,6 +185,11 @@
             state.opts[self.dest] = state.opts.get(self.dest, 0) + 1  # type: ignore
         else:
             raise ValueError(f"unknown action '{self.action}'")
+        if self.deprecated_alias and matched_opt is not None:
+            display = self.alias_names.get(matched_opt, matched_opt)
+            used = state.deprecated_aliases.setdefault(self.obj, [])
+            if display not in used:
+                used.append(display)
         state.order.append(self.obj)
 
 
@@ -219,6 +230,7 @@
         self.largs: list[str] = []
         self.rargs = rargs
         self.order: list[CoreParameter] = []
+        self.deprecated_aliases: dict[CoreParameter, list[str]] = {}
 
 
 class _OptionParser:
@@ -270,6 +282,7 @@
         action: str | None = None,
         nargs: int = 1,
         const: t.Any | None = None,
+        deprecated_alias: bool = False,
     ) -> None:
         """Adds a new option named `dest` to the parser.  The destination
         is not inferred (unlike with optparse) and needs to be explicitly
@@ -279,8 +292,19 @@
         The `obj` can be used to identify the option in the order list
         that is returned from the parser.
         """
-        opts = [_normalize_opt(opt, self.ctx) for opt in opts]
-        option = _Option(obj, opts, dest, action=action, nargs=nargs, const=const)
+        raw_opts = list(opts)
+        norm_opts = [_normalize_opt(opt, self.ctx) for opt in raw_opts]
+        alias_names = dict(zip(norm_opts, raw_opts, strict=True)) if deprecated_alias else None
+        option = _Option(
+            obj,
+            norm_opts,
+            dest,
+            action=action,
+            nargs=nargs,
+            const=const,
+            deprecated_alias=deprecated_alias,
+            alias_names=alias_names,
+        )
         self._opt_prefixes.update(option.prefixes)
         for opt in option._short_opts:
             self._short_opt[opt] = option
@@ -311,6 +335,8 @@
         except UsageError:
             if self.ctx is None or not self.ctx.resilient_parsing:
                 raise
+        if self.ctx is not None:
+            self.ctx._deprecated_aliases_used = state.deprecated_aliases
         return state.opts, state.largs, state.order
 
     def _process_args_for_args(self, state: _ParsingState) -> None:
@@ -385,7 +411,7 @@
         else:
             value = UNSET
 
-        option.process(value, state)
+        option.process(value, state, matched_opt=opt)
 
     def _match_short_opt(self, arg: str, state: _ParsingState) -> None:
         stop = False
@@ -415,7 +441,7 @@
             else:
                 value = UNSET
 
-            option.process(value, state)
+            option.process(value, state, matched_opt=opt)
 
             if stop:
                 break
__CODEFORGE_REFERENCE_PATCH__
