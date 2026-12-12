"""Protect stored camera source URIs using the existing installation key."""
import sqlalchemy as sa
from alembic import op

from mosaivue.security import CredentialCipher, KeyManager

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def convert(*, encrypt: bool) -> None:
    connection = op.get_bind()
    rows = connection.execute(sa.text("SELECT id,url FROM stream_profiles")).all()
    if not rows:
        return
    cipher = CredentialCipher(KeyManager().load())
    for identifier, url in rows:
        context = f"stream:{identifier}"
        if url.startswith("mv1:"):
            plain = cipher.decrypt(url[4:], context=context)
            if encrypt:
                continue
            value = plain
        elif encrypt:
            value = "mv1:" + cipher.encrypt(url, context=context)
        else:
            continue
        connection.execute(sa.text("UPDATE stream_profiles SET url=:url WHERE id=:id"),
                           {"url": value, "id": identifier})


def upgrade() -> None:
    convert(encrypt=True)


def downgrade() -> None:
    convert(encrypt=False)
