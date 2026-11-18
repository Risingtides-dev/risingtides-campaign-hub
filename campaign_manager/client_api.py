"""Gunicorn entry point for the isolated client-facing service."""
from flask import Flask
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from campaign_manager import db
from campaign_manager.blueprints.client_campaigns import client_campaigns_bp
from campaign_manager.config import Config
from campaign_manager.models import ClientCampaignSubmission


def create_client_api(config=None):
    app = Flask(__name__, static_folder=None)
    app.config.from_object(Config)
    if config:
        app.config.update(config)

    db.init(app.config["DATABASE_URL"], reconcile_schema=False)
    app.register_blueprint(client_campaigns_bp)

    @app.get("/health")
    def health():
        key = app.config["CLIENT_CAMPAIGN_API_KEY"]
        client_id = app.config["CLIENT_CAMPAIGN_ID"]
        if not key or not 1 <= len(client_id) <= 100 or not db.is_active():
            return {"status": "unavailable"}, 503
        try:
            with db.get_session() as session:
                session.execute(select(ClientCampaignSubmission.id).limit(1))
        except SQLAlchemyError:
            app.logger.warning("Client campaign storage unavailable")
            return {"status": "unavailable"}, 503
        return {"status": "ok"}

    return app
