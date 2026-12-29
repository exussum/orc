from contextlib import AbstractContextManager
from typing import Protocol

from orc_extras.gmail_sorter.dal.imap import Mailbox


class MailService(Protocol):
    def session(self, address: str, password: str, timeout: int) -> AbstractContextManager[Mailbox]: ...
