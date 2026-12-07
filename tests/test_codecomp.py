import pytest
import ai.codecomp as mod

CASES = [
    ("cdc_lexical_scope", (1,)),
    ("cdc_window_context", (1,)),
    ("cdc_version_invalidate", (1,)),
    ("cdc_cursor_avoid", (1,)),
    ("cdc_indent_rule", (1,)),
    ("cdc_signature_sync", (1,)),
    ("load_codecomp", (1,)),
    ("build_codecomp", (1,)),
    ("render_codecomp", (1,)),
    ("validate_codecomp", (1,)),
    ("metrics_codecomp", (1,)),
    ("audit_codecomp", (1,)),
    ("fallback_codecomp", (1,)),
    ("determinism_codecomp", (1,)),
    ("replay_codecomp", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
