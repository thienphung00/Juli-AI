"""Domain packages moved out of services/models/api/workers (repo split Phase 2, D453).

One package per module: ``domains/<name>/{services,models,api,workers}``, a ``facade.py`` that is
the only import other modules may use, and a ``MODULE.md`` with the pattern. The old paths stay as
``sys.modules`` alias shims until Phase 5; ``.importlinter.toml`` ``[forbidden.<name>]`` guards it.
"""
