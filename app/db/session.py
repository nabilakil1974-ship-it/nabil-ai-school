from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

from app.core.config import settings

# ملاحظة: connect_args خاص فقط بـ SQLite (للتجربة المحلية بدون قاعدة بيانات حقيقية)
def _normalise_database_url(url: str) -> str:
    """Render/Heroku-style ``postgres://`` URLs are rejected by SQLAlchemy 2."""
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


DATABASE_URL = _normalise_database_url(settings.DATABASE_URL)
_is_sqlite = DATABASE_URL.startswith("sqlite")
connect_args = {"check_same_thread": False} if _is_sqlite else {}

# pool_pre_ping drops connections a managed Postgres has closed while idle.
engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    **({} if _is_sqlite else {"pool_pre_ping": True}),
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    """يُستخدم كـ dependency في كل endpoint يحتاج الوصول لقاعدة البيانات."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
