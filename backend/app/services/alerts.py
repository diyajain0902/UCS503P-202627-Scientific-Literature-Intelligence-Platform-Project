"""Alerts: topic / keyword / author / followed-paper subscriptions checked against the discovery
providers, deduplicated in-app notifications, optional e-mail digests, and a periodic scheduler.

A notification is created once per (user, work): ``dedupe_key`` is unique per user, so the same
paper found by two subscriptions or two runs never notifies twice. E-mail is sent only when SMTP
is configured *and* the user enabled ``email_notifications``.
"""

import logging
import smtplib
import ssl
import threading
import uuid
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import AppError, ConflictError, InvalidInputError, NotFoundError
from app.db.platform_models import Notification, Subscription, SubscriptionKind, User
from app.discovery.models import DiscoveryQuery, normalize_doi

logger = logging.getLogger(__name__)

MAX_SUBSCRIPTIONS = 50
FIRST_RUN_WINDOW = timedelta(days=30)


class Mailer:
    """Plain SMTP (STARTTLS by default). ``configured`` is false without host and sender."""

    def __init__(self, settings: Any) -> None:
        self._s = settings

    @property
    def configured(self) -> bool:
        return bool(self._s.smtp_host and self._s.smtp_from)

    def send(self, to: str, subject: str, body: str) -> bool:
        if not self.configured:
            return False
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = self._s.smtp_from, to, subject
        message.set_content(body)
        try:
            with smtplib.SMTP(self._s.smtp_host, self._s.smtp_port, timeout=20) as smtp:
                if self._s.smtp_starttls:
                    smtp.starttls(context=ssl.create_default_context())
                if self._s.smtp_username and self._s.smtp_password:
                    smtp.login(self._s.smtp_username, self._s.smtp_password)
                smtp.send_message(message)
            return True
        except (OSError, smtplib.SMTPException) as exc:
            logger.warning("mail_send_failed", extra={"error": type(exc).__name__})
            return False

    def close(self) -> None:
        return None


class AlertService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        discovery: Any,
        mailer: Mailer | None = None,
        public_base_url: str = "",
    ) -> None:
        self._sessions = session_factory
        self._discovery = discovery
        self._mailer = mailer
        self._base = public_base_url.rstrip("/")

    # ---- subscriptions --------------------------------------------------------------------------

    def subscriptions(self, user_id: uuid.UUID) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.scalars(
                select(Subscription)
                .where(Subscription.user_id == user_id)
                .order_by(Subscription.created_at)
            )
            return [_sub_out(r) for r in rows]

    def subscribe(
        self, user_id: uuid.UUID, kind: str, value: str, label: str | None = None
    ) -> dict[str, Any]:
        if kind not in {k.value for k in SubscriptionKind}:
            raise InvalidInputError("Unknown subscription kind")
        value = " ".join(value.split())
        if kind == SubscriptionKind.PAPER_CITATIONS.value:
            doi = normalize_doi(value)
            if doi is None and not value.upper().startswith("W"):
                raise InvalidInputError("Follow a paper by DOI or OpenAlex work ID (W...)")
            value = doi or value.upper()
        if not 2 <= len(value) <= 400:
            raise InvalidInputError("Value must be 2-400 characters")
        with self._sessions() as session:
            count = (
                session.scalar(
                    select(func.count())
                    .select_from(Subscription)
                    .where(Subscription.user_id == user_id)
                )
                or 0
            )
            if count >= MAX_SUBSCRIPTIONS:
                raise InvalidInputError(f"At most {MAX_SUBSCRIPTIONS} alerts")
            exists = session.scalar(
                select(Subscription.id).where(
                    Subscription.user_id == user_id,
                    Subscription.kind == kind,
                    Subscription.value == value,
                )
            )
            if exists is not None:
                raise ConflictError("You already have this alert")
            row = Subscription(
                user_id=user_id, kind=kind, value=value, label=(label or value)[:300], active=True
            )
            session.add(row)
            session.commit()
            return _sub_out(row)

    def update_subscription(
        self, user_id: uuid.UUID, sub_id: uuid.UUID, active: bool | None, label: str | None
    ) -> dict[str, Any]:
        with self._sessions() as session:
            row = self._own(session, user_id, sub_id)
            if active is not None:
                row.active = active
            if label:
                row.label = label[:300]
            session.commit()
            return _sub_out(row)

    def unsubscribe(self, user_id: uuid.UUID, sub_id: uuid.UUID) -> None:
        with self._sessions() as session:
            session.delete(self._own(session, user_id, sub_id))
            session.commit()

    @staticmethod
    def _own(session: Session, user_id: uuid.UUID, sub_id: uuid.UUID) -> Subscription:
        row = session.get(Subscription, sub_id)
        if row is None or row.user_id != user_id:
            raise NotFoundError(f"alert {sub_id} not found")
        return row

    # ---- checking -------------------------------------------------------------------------------

    def check(self, user_id: uuid.UUID, sub_id: uuid.UUID | None = None) -> dict[str, Any]:
        with self._sessions() as session:
            stmt = select(Subscription).where(
                Subscription.user_id == user_id, Subscription.active.is_(True)
            )
            if sub_id is not None:
                self._own(session, user_id, sub_id)
                stmt = select(Subscription).where(Subscription.id == sub_id)
            subs = [
                (
                    s.id,
                    s.kind,
                    s.value,
                    s.label,
                    s.last_checked_at or (s.created_at - FIRST_RUN_WINDOW),
                )
                for s in session.scalars(stmt)
            ]
        created, errors = 0, []
        for sid, kind, value, label, since in subs:
            try:
                papers = self._find(user_id, kind, value)
            except AppError as exc:
                errors.append({"subscription_id": str(sid), "message": exc.message})
                continue
            fresh = [p for p in papers if _is_new(p, since) and not p.get("in_library")]
            created += self._notify(user_id, sid, kind, label, fresh)
            with self._sessions() as session:
                session.execute(
                    update(Subscription)
                    .where(Subscription.id == sid)
                    .values(last_checked_at=datetime.now(UTC))
                )
                session.commit()
        return {"checked": len(subs), "new_notifications": created, "errors": errors}

    def _find(self, user_id: uuid.UUID, kind: str, value: str) -> list[dict[str, Any]]:
        year = datetime.now(UTC).year
        if kind == SubscriptionKind.PAPER_CITATIONS.value:
            ids = {"doi": value} if value.startswith("10.") else {"openalex": value}
            found = self._discovery.explore(
                user_id, "recent_citations", ids=ids, limit=20, since_year=year - 1
            )
            return list(found["results"])
        mode = (
            "author"
            if kind == SubscriptionKind.AUTHOR.value
            else ("keywords" if kind == SubscriptionKind.KEYWORD.value else "all")
        )
        query = DiscoveryQuery(text=value, mode=mode, year_from=year - 1, sort="date", page_size=15)
        result = self._discovery.search(user_id, query, record=False)
        return list(result["results"])

    def _notify(
        self,
        user_id: uuid.UUID,
        sub_id: uuid.UUID,
        kind: str,
        label: str,
        papers: list[dict[str, Any]],
    ) -> int:
        if not papers:
            return 0
        verb = {"paper_citations": "New paper citing", "author": "New paper by"}.get(
            kind, "New paper on"
        )
        created = 0
        with self._sessions() as session:
            for paper in papers:
                authors = ", ".join(paper.get("authors", [])[:3])
                stmt = (
                    insert(Notification)
                    .values(
                        id=uuid.uuid4(),
                        user_id=user_id,
                        subscription_id=sub_id,
                        kind=f"alert_{kind}",
                        title=f"{verb} “{label}”: {paper['title']}"[:1000],
                        body=f"{authors} ({paper.get('year') or 'year not reported'}). "
                        f"{paper.get('venue') or ''}".strip(),
                        payload={
                            "paper": {
                                k: paper.get(k)
                                for k in (
                                    "key",
                                    "title",
                                    "authors",
                                    "year",
                                    "venue",
                                    "ids",
                                    "url",
                                    "abstract",
                                    "providers",
                                )
                            }
                        },
                        dedupe_key=f"paper:{paper['key']}"[:400],
                    )
                    .on_conflict_do_nothing(constraint="uq_notifications_user_dedupe")
                    .returning(Notification.id)
                )
                created += session.execute(stmt).scalar_one_or_none() is not None
            session.commit()
        return created

    def check_all(self) -> int:
        """Run every user's active alerts (used by the scheduler), then send e-mail digests."""
        with self._sessions() as session:
            users = list(
                session.scalars(
                    select(Subscription.user_id).where(Subscription.active.is_(True)).distinct()
                )
            )
        total = 0
        for user_id in users:
            try:
                total += int(self.check(user_id)["new_notifications"])
            except Exception:  # one user's failure must not stop the others
                logger.exception("alert_check_failed", extra={"user_id": str(user_id)})
        self.send_digests()
        return total

    def send_digests(self) -> int:
        if self._mailer is None or not self._mailer.configured:
            return 0
        sent = 0
        with self._sessions() as session:
            pending = session.execute(
                select(Notification, User)
                .join(User, User.id == Notification.user_id)
                .where(Notification.emailed_at.is_(None), Notification.read_at.is_(None))
                .order_by(Notification.created_at)
            ).all()
            by_user: dict[uuid.UUID, tuple[User, list[Notification]]] = {}
            for note, user in pending:
                if (user.preferences or {}).get("email_notifications") is True:
                    by_user.setdefault(user.id, (user, []))[1].append(note)
            for user, notes in by_user.values():
                body = "\n\n".join(f"- {n.title}\n  {n.body or ''}" for n in notes[:30])
                link = f"{self._base}/app/notifications" if self._base else ""
                ok = self._mailer.send(
                    user.email,
                    f"SLIP: {len(notes)} new research alert(s)",
                    f"{body}\n\n{link}\n\nTurn these e-mails off in your SLIP profile.",
                )
                if ok:
                    for note in notes:
                        note.emailed_at = datetime.now(UTC)
                    sent += 1
            session.commit()
        return sent

    # ---- notifications --------------------------------------------------------------------------

    def notifications(
        self, user_id: uuid.UUID, unread_only: bool = False, limit: int = 50
    ) -> dict[str, Any]:
        with self._sessions() as session:
            stmt = select(Notification).where(Notification.user_id == user_id)
            if unread_only:
                stmt = stmt.where(Notification.read_at.is_(None))
            rows = session.scalars(
                stmt.order_by(Notification.created_at.desc()).limit(max(1, min(limit, 200)))
            )
            unread = (
                session.scalar(
                    select(func.count())
                    .select_from(Notification)
                    .where(Notification.user_id == user_id, Notification.read_at.is_(None))
                )
                or 0
            )
            return {
                "unread": unread,
                "items": [
                    {
                        "id": str(n.id),
                        "kind": n.kind,
                        "title": n.title,
                        "body": n.body,
                        "payload": n.payload,
                        "read": n.read_at is not None,
                        "subscription_id": str(n.subscription_id) if n.subscription_id else None,
                        "created_at": n.created_at.isoformat(),
                    }
                    for n in rows
                ],
            }

    def mark_read(self, user_id: uuid.UUID, ids: list[uuid.UUID] | None) -> int:
        with self._sessions() as session:
            stmt = update(Notification).where(
                Notification.user_id == user_id, Notification.read_at.is_(None)
            )
            if ids:
                stmt = stmt.where(Notification.id.in_(ids))
            result = session.execute(stmt.values(read_at=datetime.now(UTC)))
            session.commit()
            return int(getattr(result, "rowcount", 0) or 0)

    def delete_notification(self, user_id: uuid.UUID, note_id: uuid.UUID) -> None:
        with self._sessions() as session:
            note = session.get(Notification, note_id)
            if note is None or note.user_id != user_id:
                raise NotFoundError(f"notification {note_id} not found")
            session.delete(note)
            session.commit()


class AlertScheduler:
    """Background thread that runs ``check_all`` every interval (first run after one interval)."""

    def __init__(self, alerts: AlertService, interval_minutes: int) -> None:
        self._alerts = alerts
        self._interval = interval_minutes * 60
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="alert-scheduler", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                created = self._alerts.check_all()
                logger.info("alerts_checked", extra={"new": created})
            except Exception:
                logger.exception("alert_scheduler_failed")

    def close(self) -> None:
        self._stop.set()


def _is_new(paper: dict[str, Any], since: datetime) -> bool:
    """Published on/after the previous check (by date when known, otherwise by year)."""
    date = paper.get("publication_date")
    if date:
        try:
            return datetime.fromisoformat(str(date)[:10]).replace(tzinfo=UTC) >= since.replace(
                hour=0, minute=0, second=0, microsecond=0
            ) - timedelta(days=7)
        except ValueError:
            pass
    year = paper.get("year")
    return isinstance(year, int) and year >= since.year


def _sub_out(row: Subscription) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "kind": row.kind,
        "value": row.value,
        "label": row.label,
        "active": row.active,
        "created_at": row.created_at.isoformat(),
        "last_checked_at": row.last_checked_at.isoformat() if row.last_checked_at else None,
    }
