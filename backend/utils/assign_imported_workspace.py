"""Assign migrated P0-P3 data to an existing account by operator decision."""

import argparse

from sqlmodel import select

from app.db.session import get_engine, write_session
from app.db.teams import Role, TeamMember, User
from app.db.tenant import LEGACY_TEAM_ID


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email", help="Email of a registered MediaScribe account")
    args = parser.parse_args()
    with write_session(get_engine()) as db:
        user = db.exec(
            select(User).where(User.email == args.email.strip().casefold())
        ).first()
        if user is None:
            parser.error(
                "Register the destination account before running this command."
            )
        owner = db.exec(
            select(TeamMember).where(
                TeamMember.team_id == LEGACY_TEAM_ID, TeamMember.role == Role.OWNER
            )
        ).first()
        if owner is not None and owner.user_id != user.id:
            parser.error("The imported workspace already has an owner.")
        member = db.get(TeamMember, (LEGACY_TEAM_ID, user.id))
        if member is None:
            db.add(TeamMember(team_id=LEGACY_TEAM_ID, user_id=user.id, role=Role.OWNER))
        else:
            member.role = Role.OWNER
    print("Imported workspace is available to the specified account.")


if __name__ == "__main__":
    main()
