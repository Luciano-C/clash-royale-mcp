import os

# Configure before the server module is imported. Real values in .env don't override
# these, because python-dotenv never replaces variables that are already set.
os.environ.update({
    "CLASHROYALE_API_KEY": "test-key",
    "CLASHROYALE_PLAYER_TAG": "#TEST",
    "MCP_PATH_SECRET": "",
    "MCP_ALLOWED_HOSTS": "",
    "MCP_BASE_URL": "http://localhost:8000",
    "MCP_AUTH_SECRET": "test-signing-key-that-is-long-enough-123",
    "GITHUB_CLIENT_ID": "gh-client",
    "GITHUB_CLIENT_SECRET": "gh-secret",
    "MCP_ALLOWED_GITHUB_USERS": "Allowed-User",
    "MCP_API_KEYS": "tester=test-api-key-0123456789abcdef0123456789",
})
