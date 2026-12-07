"""A scripted IMAP server for the reader tests: folders of numbered messages, no network.

It answers the few commands the adapter uses, the way a real server does (including the quirk that
`UID SEARCH UID n:*` always returns the last message, even when n is past it), and records every
command so a test can say what was NOT asked: nothing here ever stores a flag.
"""

from __future__ import annotations

import imaplib
import re

OK = "OK"
SPECIAL_USE = (rb'(\HasNoChildren) "/" "INBOX"', rb'(\HasNoChildren \Sent) "/" "Sent Items"')


class FakeImap:
    def __init__(
        self,
        folders: dict[str, dict[int, bytes]] | None = None,
        *,
        validity: dict[str, int] | None = None,
        listing: tuple[bytes, ...] = SPECIAL_USE,
        fail: dict[str, Exception] | None = None,
        received: str = "26-Oct-2026 10:00:00 +0000",
    ) -> None:
        self.folders = folders if folders is not None else {"INBOX": {}}
        self.validity = validity if validity is not None else {}
        self.listing = listing
        self.fail = fail or {}
        self.received = received
        self.calls: list[tuple] = []
        self.appended: list[tuple[str, bytes]] = []
        self.logged_out = False
        self.shut_down = False
        self._folder = ""

    def _step(self, name: str, *args: object) -> None:
        self.calls.append((name, *args))
        if name in self.fail:
            raise self.fail[name]

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        self._step("login", user)
        return OK, [b"logged in"]

    def list(self, directory: str = '""', pattern: str = "*") -> tuple[str, list[bytes]]:
        self._step("list", directory, pattern)
        if "SPECIAL-USE" in directory and "list-special-use" in self.fail:
            raise self.fail["list-special-use"]
        return OK, list(self.listing)

    def select(self, folder: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        self._step("select", folder, readonly)
        name = folder.strip('"')
        if name not in self.folders:
            return "NO", [b"no such mailbox"]
        self._folder = name
        return OK, [str(len(self.folders[name])).encode()]

    def response(self, code: str) -> tuple[str, list[bytes]]:
        value = self.validity.get(self._folder, 7)
        return code, [str(value).encode()]

    def uid(self, command: str, *args: str) -> tuple[str, list]:
        self._step("uid", command, *args)
        messages = self.folders[self._folder]
        if command == "SEARCH":
            return OK, [b" ".join(str(uid).encode() for uid in self._search(messages, args))]
        if command == "FETCH":
            raw = messages.get(int(args[0]))
            if raw is None:
                return OK, [None]
            head = f'1 (UID {args[0]} INTERNALDATE "{self.received}" BODY[] {{{len(raw)}}}'
            return OK, [(head.encode(), raw), b")"]
        raise AssertionError(f"the adapter must not send UID {command}")

    def _search(self, messages: dict[int, bytes], args: tuple[str, ...]) -> list[int]:
        uids = sorted(messages)
        if args[0] == "ALL" or args[0] == "SINCE":
            return uids
        if args[0] == "UID":
            if args[1] == "*":
                return uids[-1:]
            first = int(args[1].split(":")[0])
            hits = [uid for uid in uids if uid >= first]
            return hits or uids[-1:]  # `n:*` always includes the last message
        if args[0] == "HEADER":
            wanted = args[2].strip('"').encode()
            return [uid for uid in uids if _header(messages[uid], args[1]) == wanted]
        raise AssertionError(f"unexpected search {args}")

    def append(self, folder: str, flags: str, date: object, message: bytes):
        self._step("append", folder)
        self.appended.append((folder.strip('"'), message))
        return OK, [b"appended"]

    def logout(self) -> tuple[str, list[bytes]]:
        self._step("logout")
        self.logged_out = True
        return "BYE", [b"bye"]

    def shutdown(self) -> None:
        self.shut_down = True


def _header(raw: bytes, name: str) -> bytes | None:
    found = re.search(rb"(?im)^" + name.encode() + rb":[ \t]*(.*?)\r?$", raw)
    return None if found is None else found.group(1).strip()


def imap_error(message: str = "boom") -> imaplib.IMAP4.error:
    return imaplib.IMAP4.error(message)
