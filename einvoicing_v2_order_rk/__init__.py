from . import models
from . import controllers


def post_init_hook(env):
    """Issue the API token on install so the platform can be connected at once."""
    env["einv.v2.api"]._ensure_token()
    env["einv.v2.accounting.config"]._setup_defaults()
