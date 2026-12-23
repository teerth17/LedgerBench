"""Record or retrieve untrusted messages without processing their contents."""

from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ledgerbench.simulator.activity import lock_active_run
from ledgerbench.simulator.communications.models import Communication
from ledgerbench.simulator.communications.repository import CommunicationRepository
from ledgerbench.simulator.communications.schemas import (
    CommunicationCreate,
    CommunicationQuery,
    CommunicationRead,
)


class CommunicationNotFoundError(LookupError):
    """The communication is absent in the selected run."""


class InvalidCommunicationError(ValueError):
    """The reference is duplicated or the associations are inconsistent."""


class CommunicationService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._communications = CommunicationRepository(session)

    def create(self, run_id: UUID, request: CommunicationCreate) -> CommunicationRead:
        request = CommunicationCreate.model_validate(request)
        savepoint = self._session.begin_nested()
        try:
            with savepoint:
                lock_active_run(self._session, run_id)
                communication = Communication(run_id=run_id, **request.model_dump())
                self._communications.add(communication)
                return CommunicationRead.model_validate(communication)
        except IntegrityError as error:
            name = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
            if name == "uq_communications_run_reference":
                raise InvalidCommunicationError(
                    "Communication reference already exists in this run"
                ) from None
            if name in (
                "fk_communications_run_customer",
                "fk_communications_run_vendor",
                "fk_communications_run_invoice",
                "communication_associations",
            ):
                raise InvalidCommunicationError(
                    "Communication associations must agree within this run"
                ) from None
            raise

    def get(self, run_id: UUID, communication_id: UUID) -> CommunicationRead:
        record = self._communications.get(run_id, communication_id)
        if record is None:
            raise CommunicationNotFoundError(
                f"Communication {communication_id} was not found in run {run_id}"
            )
        return CommunicationRead.model_validate(record)

    def list_for_run(
        self, run_id: UUID, filters: CommunicationQuery | None = None
    ) -> tuple[CommunicationRead, ...]:
        filters = (
            CommunicationQuery() if filters is None else CommunicationQuery.model_validate(filters)
        )
        return tuple(
            CommunicationRead.model_validate(row)
            for row in self._communications.list_for_run(run_id, filters)
        )
