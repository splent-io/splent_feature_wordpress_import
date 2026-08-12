"""
wordpress_import feature configuration.

Reads this feature's environment variables into Flask app.config, which is
what templates and services see.

Every variable read here belongs under [tool.splent.config] in
pyproject.toml as well, with the same default. That block is how a product
learns the knob exists and what happens if it leaves it alone, and the two
disagreeing means behaviour depends on whether product:env --merge has run.

To regenerate from source code: splent feature:inject-config splent_feature_wordpress_import
"""

import os


def inject_config(app):
    app.config.update(
        {
            # The WordPress site imports default to when no --base-url is given.
            "WP_IMPORT_BASE_URL": os.getenv("WP_IMPORT_BASE_URL", ""),
        }
    )
