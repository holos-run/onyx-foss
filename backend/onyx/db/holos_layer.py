"""Database operations of a Holos persistence layer's setup and watch
(onyx.holos_layer_setup, onyx.holos_layer_watch)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.credential_families import to_stored_credential_json
from onyx.db.enums import AccessType, ConnectorCredentialPairStatus, ProcessingMode
from onyx.db.models import Connector, ConnectorCredentialPair, Credential


def fetch_cc_pair_by_name(
    db_session: Session, name: str
) -> ConnectorCredentialPair | None:
    """The first pair of that name, by id."""
    return db_session.scalars(
        select(ConnectorCredentialPair)
        .where(ConnectorCredentialPair.name == name)
        .order_by(ConnectorCredentialPair.id)
        .limit(1)
    ).first()


def fetch_connector_id_by_name_and_source(
    db_session: Session, name: str, source: DocumentSource
) -> int | None:
    return db_session.scalars(
        select(Connector.id)
        .where(Connector.name == name, Connector.source == source)
        .order_by(Connector.id)
        .limit(1)
    ).first()


def create_unowned_public_cc_pair(
    db_session: Session,
    connector_id: int,
    source: DocumentSource,
    name: str,
) -> int:
    """Pair the connector with a new empty credential, public and SCHEDULED,
    as POST /admin/connector-with-mock-credential does, but with no owner: a
    layer has no users when it is built. Onyx's own DefaultCCPair has no owner
    either. Returns the pair's id."""
    credential = Credential(
        credential_json=to_stored_credential_json(source, {}, None),
        user_id=None,
        admin_public=True,
        source=source,
    )
    db_session.add(credential)
    db_session.flush()

    pair = ConnectorCredentialPair(
        creator_id=None,
        connector_id=connector_id,
        credential_id=credential.id,
        name=name,
        status=ConnectorCredentialPairStatus.SCHEDULED,
        access_type=AccessType.PUBLIC,
        processing_mode=ProcessingMode.REGULAR,
    )
    db_session.add(pair)
    db_session.commit()
    return pair.id
