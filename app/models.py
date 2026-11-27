import uuid
from datetime import datetime

from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash

from app.extensions import db, login_manager


class Admin(UserMixin, db.Model):
    """Authenticated shop owner / operator."""

    __tablename__ = "admins"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    # 'admin' can manage staff and customer records; 'operator' handles loyalty work.
    role = db.Column(db.String(20), nullable=False, default="admin")
    # UI preference: 'mobile' or 'desktop'
    display_mode = db.Column(db.String(10), nullable=False, default="desktop")

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


@login_manager.user_loader
def load_user(user_id: str):
    return db.session.get(Admin, int(user_id))


class Customer(db.Model):
    """Loyalty programme participant."""

    __tablename__ = "customers"

    id = db.Column(
        db.String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    email = db.Column(db.String(120), unique=True, nullable=True)
    first_name = db.Column(db.String(64), nullable=True)
    last_name = db.Column(db.String(64), nullable=True)
    phone_number = db.Column(db.String(12), nullable=True)
    points = db.Column(db.Integer, nullable=False, default=0)
    # Per-track balances: {"medium": 5, "large": 3}
    # For single-track configs this is {} and `points` is used directly.
    track_points = db.Column(db.JSON, nullable=True, default=dict)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    wallet_cards = db.relationship(
        "WalletCard",
        backref="customer",
        lazy=True,
        cascade="all, delete-orphan",
    )
    apple_pass_links = db.relationship(
        "ApplePassLink",
        backref="customer",
        lazy=True,
        cascade="all, delete-orphan",
    )
    apple_pass = db.relationship(
        "ApplePass",
        backref="customer",
        uselist=False,
        cascade="all, delete-orphan",
    )
    transactions = db.relationship(
        "PointTransaction",
        backref="customer",
        lazy=True,
        cascade="all, delete-orphan",
    )

    @property
    def display_name(self) -> str:
        parts = [self.first_name or "", self.last_name or ""]
        name = " ".join(p for p in parts if p).strip()
        return name if name else f"Customer #{self.id[:8]}"


class WalletCard(db.Model):
    """A digital wallet pass linked to a customer."""

    __tablename__ = "wallet_cards"

    id = db.Column(
        db.String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    customer_id = db.Column(
        db.String(36), db.ForeignKey("customers.id"), nullable=False
    )
    # 'google' | 'apple' | 'samsung'
    wallet_type = db.Column(db.String(20), nullable=False)
    # Provider-side pass ID (for push updates)
    pass_id = db.Column(db.String(256), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint("customer_id", "wallet_type", name="uq_customer_wallet"),
    )


class ApplePassLink(db.Model):
    """Temporary bearer link for a generated Apple Wallet pass."""

    __tablename__ = "apple_pass_links"

    token_hash = db.Column(db.String(64), primary_key=True)
    customer_id = db.Column(
        db.String(36), db.ForeignKey("customers.id"), nullable=False
    )
    pass_data = db.Column(db.LargeBinary, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)


class ApplePass(db.Model):
    """Persistent identity and update credentials for an Apple Wallet pass."""

    __tablename__ = "apple_passes"

    customer_id = db.Column(
        db.String(36), db.ForeignKey("customers.id"), primary_key=True
    )
    pass_type_id = db.Column(db.String(255), nullable=False)
    auth_token = db.Column(db.String(128), nullable=False)
    update_tag = db.Column(db.BigInteger, nullable=False, default=0)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    registrations = db.relationship(
        "ApplePassRegistration", backref="apple_pass", cascade="all, delete-orphan"
    )
    push_jobs = db.relationship(
        "ApplePushJob", backref="apple_pass", cascade="all, delete-orphan"
    )


class AppleDevice(db.Model):
    __tablename__ = "apple_wallet_devices"

    library_id = db.Column(db.String(255), primary_key=True)
    push_token = db.Column(db.String(512), nullable=False)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    registrations = db.relationship(
        "ApplePassRegistration", backref="device", cascade="all, delete-orphan"
    )


class ApplePassRegistration(db.Model):
    __tablename__ = "apple_pass_registrations"

    device_id = db.Column(
        db.String(255), db.ForeignKey("apple_wallet_devices.library_id"), primary_key=True
    )
    customer_id = db.Column(
        db.String(36), db.ForeignKey("apple_passes.customer_id"), primary_key=True
    )


class AppleUpdateClock(db.Model):
    __tablename__ = "apple_update_clock"

    id = db.Column(db.Integer, primary_key=True)
    value = db.Column(db.BigInteger, nullable=False, default=0)


class ApplePushJob(db.Model):
    __tablename__ = "apple_push_jobs"

    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(
        db.String(36), db.ForeignKey("apple_passes.customer_id"), nullable=False, index=True
    )
    attempts = db.Column(db.Integer, nullable=False, default=0)
    next_attempt_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)


class PointTransaction(db.Model):
    """Immutable audit record for every points change."""

    __tablename__ = "point_transactions"

    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(
        db.String(36), db.ForeignKey("customers.id"), nullable=False
    )
    action_id = db.Column(db.String(64), nullable=False)
    action_name = db.Column(db.String(128), nullable=False)
    points_delta = db.Column(db.Integer, nullable=False)
    track_id = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
