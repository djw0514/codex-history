"""Hide recognizable credentials in user-visible history, snippets and exports."""

import re


TOKEN = re.compile(r"""(?ix)
    \b(?:sk-[\w-]{12,}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{4,})\b
    |(?:
        (?:access_token|refresh_token|id_token|api[_-]?key|password|token)["']?\s*[:=]\s*
        |--(?:password|api-key|token)[ \t]+
        |\bbearer\s+
    )
    (?:bearer\s+)?  # token=Bearer VALUE must consume the credential too.
    (?:
        # Commands and titles may be truncated before the closing quote.
        "(?:[^"\\\r\n]|\\.|"")*"?
        |'(?:[^'\\\r\n]|\\.|'')*'?
        |[^\s"',;]+
    )
    """)


def redact(text):
    return TOKEN.sub("〔凭据已隐藏〕", str(text))
