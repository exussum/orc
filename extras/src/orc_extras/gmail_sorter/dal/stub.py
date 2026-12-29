from contextlib import AbstractContextManager, nullcontext

from orc_extras.gmail_sorter.dal.imap import ImapResult, Mailbox


class _EmptyAccount:
    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> ImapResult:
        return "OK", []

    def list(self, directory: str = "", pattern: str = "*") -> ImapResult:
        return "OK", []

    def uid(self, command: str, *args: str) -> ImapResult:
        return "OK", [b""]

    def logout(self) -> object:
        return None


def session(address: str, password: str, timeout: int) -> AbstractContextManager[Mailbox]:
    return nullcontext(Mailbox(_EmptyAccount()))
