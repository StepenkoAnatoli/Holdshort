#!/usr/bin/env python3
"""One synthetic credential for every class of check_secrets.PATTERNS, for the tests.

Each is put together here at run time, so no credential-shaped text is tracked (tools/test_fixture_key_hygiene.py, and
GitHub's push protection). None was ever a credential.
"""
from __future__ import annotations

MIXED = "A1b2C3d4E5"
_HEAD = "PRIVATE " + "KEY-----"
KEY_BODY = "\n".join([MIXED * 6 + "Zz9/"] * 3 + ["Qq8+" * 5 + "=="])


def private_key(kind: str = "", newline: str = "\n") -> str:
    return ("-----BEGIN " + kind + _HEAD + "\n" + KEY_BODY + "\n-----END " + kind + _HEAD).replace("\n", newline)


SAMPLES = {
    "github-pat-fine-grained": "github_pat_" + MIXED * 6,
    "github-pat-classic": "ghp_" + MIXED * 4,
    "github-oauth": "gho_" + MIXED * 4,
    "github-user-to-server": "ghu_" + MIXED * 4,
    "github-server-to-server": "ghs_" + MIXED * 4,
    "github-refresh": "ghr_" + MIXED * 4,
    "github-app-jwt": "ghs_" + "123456_" + "eyJ" + MIXED * 3 + ".eyJ" + MIXED * 5 + "." + MIXED * 4,
    "xai-key": "xai-" + MIXED * 8,
    "aws-access-key-id": "AKIA" + "Q2W3E4R5" * 2,
    "aws-session-key-id": "ASIA" + "Q2W3E4R5" * 2,
    "private-key": private_key("RSA "),
    "google-api-key": "AIza" + MIXED * 3 + "Zz_-9",
    "google-auth-key": "AQ." + "Ab8" + MIXED * 5,
    "google-client-key": "GOCSPX-" + MIXED * 2 + "Zz_-9Yy8",
    "google-oauth-access": "ya29." + "c." + "b0" + MIXED * 5,
    "slack-key": "xoxb-" + "1234567890-" * 2 + MIXED * 2,
    "slack-app-key": "xapp-" + "1-" + "A0123456789-1234567890-" + MIXED * 4,
    "slack-webhook": "hooks.slack" + ".com/services/T0123ABCD/B0123ABCD/" + MIXED * 2,
    "gitlab-pat": "glpat-" + MIXED * 2,
    "npm-key": "npm_" + MIXED * 3 + "Zz9Yy8",
    "huggingface-key": "hf_" + "AbCdEfGhIj" * 3 + "KlMn",
    "pypi-key": "pypi-" + "AgEIcHlwaS5vcmc" + MIXED * 6,
    "groq-key": "gsk_" + MIXED * 5,
    "stripe-key": "sk_live_" + MIXED * 3,
    "stripe-restricted-key": "rk_live_" + MIXED * 3,
    "sendgrid-key": "SG" + "." + MIXED * 2 + "Zz" + "." + MIXED * 4 + "Zz9",
    "azure-client-secret": "aB18Q" + "~" + MIXED * 3 + "Zz_9",
    "telegram-bot-key": "1234567890" + ":AA" + MIXED * 3 + "Zz_",
    "anthropic-key": "sk-ant-" + "fake0123456789" + "abcdef0123",
    "openai-style-key": "sk-proj-" + MIXED * 4,
    "generic-sk-key": "sk-" + MIXED * 4,
    "key-assignment": "api_key = " + "z" * 20,
    "bearer-token": "Authoriz" + "ation: Bearer " + "t" * 20,
    "aws-secret-key": "aws_secret_access_key = " + "wJa1rXUtnF3MI/K7MD+NG/" + "bPxRfiCYq2w3e4r5t6",
    "named-secret-mixed": "CLIENT_" + "SECRET=" + "Ab1-" * 6,
    "named-secret": "CLIENT_" + "SECRET=" + MIXED * 2 + "/" + MIXED,
}

# What stands in ordinary code, prose and records and is no credential
ORDINARY = (
    "access_token=get_installation_token(app)", "max_tokens: 16000", "token_count = 123456789012345678901234",
    "commit f926e30e4f1c2d3b4a5968778695a4b3c2d1e0f9", "sha256=" + "0123456789abcdef" * 4, "xai-grok-4-fast-reasoning",
    "hf_internationalbusinessmachinesresearch", "npm_config_registry=https://registry.npmjs.org", "npm_lifecycle_event",
    "pypi-publish", "the AKIA prefix", "ASIAN-PACIFIC", "xoxo-hugs", "hooks.slack" + ".com/services/", "ghp_ and gho_",
    "-----BEGIN PUBLIC KEY-----", "-----BEGIN CERTIFICATE-----", "a PRIVATE KEY block", "secret_key = os.environ['K']",
    "GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}", "OPENAI_API_KEY=", "ANTHROPIC_API_KEY=your-key-goes-right-here",
    # what stands where a key would: references and placeholders
    "OPENAI_API_KEY=$OPENAI_KEY", "OPENAI_API_KEY=${OPENAI_API_KEY}", "OPENAI_API_KEY=<your key>",
    "OPENAI_API_KEY=your_openai_api_key_goes_here", "OPENAI_API_KEY=" + "x" * 28, "OPENAI_API_KEY=sk-...",
    "OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}", 'OPENAI_API_KEY="$(cat key.txt)"', "OPENAI_API_KEY=%OPENAI_API_KEY%",
    "OPENAI_API_KEY = os.environ['OPENAI_API_KEY']", 'OPENAI_API_KEY = os.getenv("OPENAI_API_KEY_V2_PROD")',
    "apiKey: process.env.OPENAI_API_KEY", "client_secret = var.client_secret_2024_production",
    "aws_secret_access_key = ${AWS_SECRET_ACCESS_KEY}", "secret_key = settings.SECRET_KEY",
    # names, not values: no run of 16 letters and digits, or no digit
    "x_secret = oauth2_client_secret", "csrf_token = make_csrf_token_v2_for(request)",
    "tls_secret: my-app-tls-secret-2024-prod-cert", "db_password: postgres-credentials-2024-prod",
    "OPENAI_API_KEY=your_openai_api_key_goes_here_123", "page_token: 123e4567-e89b-12d3-a456-426614174000",
    'os.environ["ANTHROPIC_API_KEY"] = "dummy-end_turn-input_tokens-assistant-model-5-5"',
    "OPENAI_API_KEY=Your-Key-Goes-Here-For-2",
    "password: hunter2", "sk_live_ keys", "aws_secret_access_key = <your secret>", "AIza...", "ya29.", "glpat-xxxx",
    "Authorization: Bearer <token>", "task-0123456789-abcdefghijklmnop-qrstuvwxyz",
    # what stands near the forms of a named value, and near the shapes of SendGrid's, Azure's and Telegram's keys
    "api_key: str = os.environ['OPENAI_API_KEY']", "token: Optional[str] = None", "def f(token: str, secret: bytes = b''): pass",
    "--api-key $OPENAI_API_KEY", "--token <your token>", "--password-file /run/secrets/db_password_2024",
    "use --token to pass a token", "API_KEY_1=", "token_1 = tokens[1]", "MSG.sender.name", "SG.", "8Q~", "at 12345678:AA", "12:AAAA",
    "-----BEGIN%20CERTIFICATE-----", "-----BEGIN+PUBLIC+KEY-----")
