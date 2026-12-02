from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column
from werkzeug.security import check_password_hash, generate_password_hash

from ..database import db


class User(db.Model):
    __tablename__ = "users"

    # Auto-incrementing integer primary key
    id: Mapped[int] = mapped_column(primary_key=True)

    # Unique username with a max length of 80 characters
    username: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)

    # Stores the salted password hash (never store plain-text passwords)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)

    def set_password(self, password: str) -> None:
        """Hashes a plain-text password and stores it on the model."""
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        """Verifies a plain-text password against the stored hash."""
        return check_password_hash(self.password_hash, password)
