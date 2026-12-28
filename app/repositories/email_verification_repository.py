from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.email_verification import EmailVerification


class EmailVerificationRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(
        self,
        *,
        email: str,
        full_name: str,
        password_hash: str,
        code_hash: str,
        expires_at: datetime,
        verified_at: Optional[datetime] = None,
        setup_token_hash: Optional[str] = None,
        setup_expires_at: Optional[datetime] = None,
    ) -> EmailVerification:
        row = EmailVerification(
            email=email.strip().lower(),
            full_name=full_name.strip(),
            password_hash=password_hash,
            code_hash=code_hash,
            attempts=0,
            expires_at=expires_at,
            verified_at=verified_at,
            setup_token_hash=setup_token_hash,
            setup_expires_at=setup_expires_at,
        )
        self.db.add(row)
        self.db.flush()
        return row

    def get_latest_pending_code_for_email(self, email: str) -> Optional[EmailVerification]:
        stmt = (
            select(EmailVerification)
            .where(
                EmailVerification.email == email.strip().lower(),
                EmailVerification.verified_at.is_(None),
                EmailVerification.completed_at.is_(None),
            )
            .order_by(EmailVerification.created_at.desc())
            .limit(1)
        )
        return self.db.scalar(stmt)

    def get_by_setup_token_hash(self, setup_token_hash: str) -> Optional[EmailVerification]:
        stmt = (
            select(EmailVerification)
            .where(
                EmailVerification.setup_token_hash == setup_token_hash,
                EmailVerification.verified_at.is_not(None),
                EmailVerification.completed_at.is_(None),
            )
            .order_by(EmailVerification.created_at.desc())
            .limit(1)
        )
        return self.db.scalar(stmt)

    def mark_all_completed_for_email(self, email: str, completed_at: datetime) -> None:
        stmt = select(EmailVerification).where(
            EmailVerification.email == email.strip().lower(),
            EmailVerification.completed_at.is_(None),
        )
        for row in self.db.scalars(stmt).all():
            row.completed_at = completed_at
