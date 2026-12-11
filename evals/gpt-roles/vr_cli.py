#!/usr/bin/env python3
"""Run the frozen challenger and QA comparison with the GPT role harness."""

import gr_validation
import gr_cli

if __name__ == "__main__":
    gr_validation.install()
    raise SystemExit(gr_cli.main())
