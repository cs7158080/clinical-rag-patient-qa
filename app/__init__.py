"""Clinical RAG app package.

TLS trust (K7, user 2026-12-01): verify HTTPS certificates against the operating
system's certificate store instead of Python's bundled certifi list.

Content filters such as NetFree re-sign HTTPS traffic with their own root CA, which
their installer adds to the Windows store. certifi does not contain it, so every
Anthropic / Cohere / Pinecone call failed with "self signed certificate in certificate
chain". Verification stays fully on — only the trusted roots now come from Windows.

Done here, at package import, so it runs before any HTTP client is created — for the
app (app.main / app.desktop), the setup helpers and every script that imports app.*.
"""

import truststore

truststore.inject_into_ssl()
