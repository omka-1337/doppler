"""Who besides the owner may use the dashboard, and what they may do there.

The main server's owner and its Administrators are never in here: they have full
access because Discord says so, and are asked about there. Everyone else signs
up with their Discord account and can do nothing until an owner lets them in.

One file for the whole install, ``savedata/staff.json``. The dashboard is the
only one that writes it. It is not part of a backup, or restoring an old one
would let people back in who have been removed since.
"""

import json
import re
import time
from dataclasses import asdict, dataclass, field
from urllib.parse import quote, unquote

from dopplerbot import instances

FILENAME = "staff.json"

MODERATOR, MANAGER, OWNER = "moderator", "manager", "owner"
# From least to most. Each may do everything the ones before it may.
ROLES = (MODERATOR, MANAGER, OWNER)
# What can be given to someone; being an owner is up to Discord.
STAFF_ROLES = (MODERATOR, MANAGER)

PENDING, ACTIVE, DECLINED = "pending", "active", "declined"

# Anyone who can open the login page can ask, so the list needs an end.
MAX_PENDING = 100

_USER_ID = re.compile(r"^[0-9]{15,22}$")


class StaffError(Exception):
    """Something the person can act on; the message is shown to them."""


@dataclass
class Member:
    id: str
    name: str = ""
    username: str = ""
    avatar_url: str | None = None
    status: str = PENDING
    role: str = ""
    # Which bots they may open, and for moderators also which plugins' pages.
    bots: list[str] = field(default_factory=list)
    plugins: list[str] = field(default_factory=list)
    asked_at: int = 0


@dataclass(frozen=True)
class Access:
    """What one signed-in person may do."""

    role: str
    bots: frozenset[str] = frozenset()
    plugins: frozenset[str] = frozenset()

    @property
    def is_owner(self) -> bool:
        return self.role == OWNER

    def at_least(self, role: str) -> bool:
        return ROLES.index(self.role) >= ROLES.index(role)

    def may_use_bot(self, bot_id: str) -> bool:
        return self.is_owner or bot_id in self.bots

    def may_open_page(self, plugin_id: str) -> bool:
        return self.at_least(MANAGER) or plugin_id in self.plugins


FULL_ACCESS = Access(OWNER)

# Set by the dashboard on requests to a plugin's endpoints: who is signed in. Missing
# while login has not been set up.
USER_HEADER = "X-Doppler-User"


@dataclass(frozen=True)
class DashboardUser:
    """Someone signed in to the dashboard; plugins get it from ctx.request_user()."""

    id: int    # their Discord user id
    name: str  # their display name as of their last login
    role: str  # "owner", "manager" or "moderator"

    def to_header(self) -> str:
        # Headers are ASCII, and names are not.
        return quote(json.dumps({"id": self.id, "name": self.name, "role": self.role}))

    @classmethod
    def from_header(cls, value: str) -> "DashboardUser":
        data = json.loads(unquote(value))
        return cls(int(data["id"]), data["name"], data["role"])


def _file():
    return instances.SAVEDATA_ROOT / FILENAME


def load() -> tuple[bool, list[Member]]:
    """Whether people may ask for access, and everyone who has.

    Like the registry of bots, a damaged file raises instead of counting as an
    empty one, which the next change would then write over it.
    """
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return True, []
    known = Member.__dataclass_fields__
    return bool(data.get("open", True)), [
        Member(**{k: v for k, v in entry.items() if k in known}) for entry in data["members"]
    ]


def _save(signup_open: bool, members: list[Member]) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix(".tmp")
    staging.write_text(
        json.dumps({"open": signup_open, "members": [asdict(m) for m in members]}, indent=2) + "\n",
        encoding="utf-8",
    )
    staging.replace(path)


def find(user_id: str) -> Member | None:
    return next((m for m in load()[1] if m.id == user_id), None)


def access_for(user_id: str) -> Access | None:
    """None for anyone who has not been let in."""
    member = find(user_id)
    if member is None or member.status != ACTIVE or member.role not in STAFF_ROLES:
        return None
    return Access(member.role, frozenset(member.bots), frozenset(member.plugins))


def ask(user_id: str, name: str, username: str, avatar_url: str | None) -> None:
    """Put someone on the waiting list. Asking again changes nothing."""
    if not _USER_ID.match(user_id):
        raise ValueError(f"Invalid user id {user_id!r}")
    signup_open, members = load()
    if any(m.id == user_id for m in members):
        return
    if not signup_open:
        raise StaffError("Sign-up is closed. Ask the owner to open it.")
    if sum(m.status == PENDING for m in members) >= MAX_PENDING:
        raise StaffError("Too many people are waiting already. Ask the owner to look at the list.")
    members.append(Member(user_id, name, username, avatar_url, asked_at=int(time.time())))
    _save(signup_open, members)


def refresh(user_id: str, name: str, username: str, avatar_url: str | None) -> None:
    """Keep the name and picture current, as of someone's latest login."""
    signup_open, members = load()
    member = next((m for m in members if m.id == user_id), None)
    if member and (member.name, member.username, member.avatar_url) != (name, username, avatar_url):
        member.name, member.username, member.avatar_url = name, username, avatar_url
        _save(signup_open, members)


def set_open(signup_open: bool) -> None:
    _save(signup_open, load()[1])


def _change(user_id: str, **changes) -> None:
    signup_open, members = load()
    member = next((m for m in members if m.id == user_id), None)
    if member is None:
        raise KeyError(user_id)
    for key, value in changes.items():
        setattr(member, key, value)
    _save(signup_open, members)


def allow(user_id: str, role: str, bots: list[str], plugins: list[str]) -> None:
    """Let someone in, or change what they may do."""
    if role not in STAFF_ROLES:
        raise StaffError("Choose a role.")
    if not bots:
        raise StaffError("Choose at least one bot.")
    _change(user_id, status=ACTIVE, role=role, bots=sorted(set(bots)),
            plugins=sorted(set(plugins)) if role == MODERATOR else [])


def decline(user_id: str) -> None:
    """Refuse someone, or shut them out. They stay listed and cannot ask again."""
    _change(user_id, status=DECLINED, role="", bots=[], plugins=[])


def remove(user_id: str) -> None:
    """Forget someone altogether. They may ask again."""
    signup_open, members = load()
    _save(signup_open, [m for m in members if m.id != user_id])
