"""Keep the -1g prefill rejection state out of ~ during tests.

neon_blocks.zerog_prefill() consults ~/.local/state/jm/1g-prefill-rejects.json
by default and the -1g form writes to it; without this redirect a run of the
form-driving tests would record real rejections and the untouched-prefill
tests would start seeing the next goal (2026-11-09). Set at import so every
subprocess inherits it; neon_blocks reads the env var at call time.
"""
import os
import tempfile

os.environ.setdefault("JM_1G_PREFILL_REJECTS",
                      os.path.join(tempfile.mkdtemp(prefix="jm-test-1g-rejects-"), "rejects.json"))

# -1g history suggestions (2026-12-26): goal_history reads the build-order
# archives under ~/vault/g245; point it at an empty dir so the form, dtd and
# -2n tests never see JM's real goals.
os.environ.setdefault("JM_1G_HISTORY_ROOTS", tempfile.mkdtemp(prefix="jm-test-1g-history-"))
