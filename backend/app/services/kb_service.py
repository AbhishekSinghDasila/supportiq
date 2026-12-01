"""Knowledge-base management (admin only)."""
from __future__ import annotations

import uuid

from app.core.errors import Forbidden, NotFound, ValidationFailed
from app.domain.models import AuditEvent, KBArticle, Principal, Role
from app.domain.ports import UnitOfWorkFactory
from app.infrastructure.retrieval import chunk_text


class KnowledgeService:
    def __init__(self, uow_factory: UnitOfWorkFactory):
        self._uow = uow_factory

    @staticmethod
    def _require_admin(actor: Principal) -> None:
        if actor.role is not Role.ADMIN:
            raise Forbidden("Only admins can manage the knowledge base")

    def create(self, actor: Principal, title: str, body: str) -> KBArticle:
        self._require_admin(actor)
        chunks = chunk_text(body)
        if not title.strip() or not chunks:
            raise ValidationFailed("Title and body are required")
        article = KBArticle(id=uuid.uuid4(), tenant_id=actor.tenant_id, title=title.strip(), body=body,
                            created_by=actor.user_id)
        with self._uow() as uow:
            uow.kb.add(article, chunks)
            uow.audit.add(AuditEvent(tenant_id=actor.tenant_id, actor_id=actor.user_id, action="kb.created",
                                     resource=f"kb:{article.id}", details={"chunks": len(chunks)}))
            uow.commit()
        return article

    def list(self, actor: Principal) -> list[KBArticle]:
        if not actor.is_staff:
            raise Forbidden("Staff only")
        with self._uow() as uow:
            return uow.kb.list(actor.tenant_id)

    def delete(self, actor: Principal, article_id: uuid.UUID) -> None:
        self._require_admin(actor)
        with self._uow() as uow:
            if not uow.kb.delete(actor.tenant_id, article_id):
                raise NotFound("Article not found")
            uow.audit.add(AuditEvent(tenant_id=actor.tenant_id, actor_id=actor.user_id, action="kb.deleted",
                                     resource=f"kb:{article_id}"))
            uow.commit()
