"""Keep every test away from the Herdr core and window of the user who runs the tests."""

import os

for name in [name for name in os.environ if name.startswith(("HC_", "HERDR_"))]:
    del os.environ[name]
os.environ["HC_SOCKET"] = "/nonexistent/herdr-core.sock"
os.environ["HERDR_APP_HOME"] = "/nonexistent/herdr-app"
