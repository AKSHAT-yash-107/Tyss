#!/usr/bin/env bash
set -euo pipefail

git -C /workspace apply --whitespace=nowarn - <<'__CODEFORGE_REFERENCE_PATCH__'
--- a/src/click/core.py
+++ b/src/click/core.py
@@ -2984,6 +2984,7 @@
         self,
         param_decls: cabc.Sequence[str] | None = None,
         show_default: bool | str | None = None,
+        conflicts_with: cabc.Iterable[str] | cabc.Iterable[Option] | None = None,
         prompt: bool | str = False,
         confirmation_prompt: bool | str = False,
         prompt_required: bool = True,
@@ -3053,6 +3054,7 @@
         self.show_default = show_default
         self.show_choices = show_choices
         self.show_envvar = show_envvar
+        self.conflicts_with = conflicts_with
 
         # Phase 5: validate. Raises on illegal kwarg combinations.
         self._validate(prompt, deprecated)
@@ -3678,6 +3680,20 @@
             value = self.prompt_for_value(ctx)
             source = ParameterSource.PROMPT
 
+        if source >= ParameterSource.COMMANDLINE and self.conflicts_with:
+            for other in self.conflicts_with:
+                other_name = other if isinstance(other, str) else other.name
+                other_opt = other if isinstance(other, Option) else None
+                if other_opt is None:
+                    for p in ctx.command.params:
+                        if isinstance(p, Option) and (other_name in p.opts or other_name in p.secondary_opts or p.name == other_name.lstrip("-").replace("-", "_")):
+                            other_opt = p
+                            break
+                if other_opt is not None:
+                    val, src = other_opt.consume_value(ctx, opts)
+                    if src >= ParameterSource.COMMANDLINE and val is not UNSET and val is not False:
+                        raise BadParameter(_("Options {name} and {other} are mutually exclusive.").format(name=self.opts[0] if self.opts else self.name, other=other_name))
+
         return value, source
 
     def process_value(self, ctx: Context, value: t.Any) -> t.Any:
__CODEFORGE_REFERENCE_PATCH__
