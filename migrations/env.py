from alembic import context

from app.config import settings
from app.db import engine
from app.models import Base
from app.support_models import SupportAudit  # noqa: F401 - register audit metadata
import app.billing.models


if context.is_offline_mode():
    context.configure(
        url=settings().database_url,
        target_metadata=Base.metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    with engine().connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()
