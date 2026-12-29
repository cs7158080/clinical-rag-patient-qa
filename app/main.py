try:
    import nest_asyncio
    nest_asyncio.apply()
except ImportError:
    pass

import os
import logging
import secrets
from app.config import get_config
from app.logging_setup import setup_logging
from app.storage.db import init_db
from app.storage.pinecone_client import init_pinecone

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 7860

logger = logging.getLogger(__name__)


def create_app(config, token: str):
    """Initialise storage and build the UI server (shared by main() and app.desktop)."""
    os.makedirs(config.data_dir, exist_ok=True)
    os.makedirs(config.logs_dir, exist_ok=True)

    db_path = os.path.join(config.data_dir, 'clinical_rag.db')
    reid_map_path = os.path.join(config.data_dir, 'reid_map.json')

    init_db(db_path)
    logger.info("Database initialized")

    try:
        pinecone_index = init_pinecone(config.pinecone_api_key, config.pinecone.index_name)
        logger.info("Pinecone connected")
    except Exception as e:
        logger.warning(f"Pinecone unavailable: {e}. Semantic search will be disabled.")
        pinecone_index = None

    from app.api.actions import ActionContext
    from app.api.server import ApiServer, create_api
    ctx = ActionContext(config, db_path, pinecone_index, reid_map_path)
    return ApiServer(create_api(ctx, token)), pinecone_index is not None


def main():
    config = get_config()
    setup_logging(config)
    token = secrets.token_urlsafe(32)
    app, _ = create_app(config, token)
    url = f"http://{SERVER_HOST}:{SERVER_PORT}/"
    logger.info("Starting server at %s", url)
    print(f"Open this address (new on every start): {url}#{token}", flush=True)  # never logged
    app.launch(SERVER_HOST, SERVER_PORT)


if __name__ == "__main__":
    main()
