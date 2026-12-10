"""Retired: this script printed access tokens to the terminal in plain text.

Use scripts/refresh_instagram_token.py instead. It reads secrets with hidden input,
writes the Page token straight to the macOS Keychain and the GitHub secrets via
stdin, and only prints a debug_token summary.
"""

import sys

if __name__ == "__main__":
    print(
        "get_long_lived_token.py is retired because it printed tokens.\n"
        "Run instead:  python scripts/refresh_instagram_token.py",
        file=sys.stderr,
    )
    sys.exit(2)
