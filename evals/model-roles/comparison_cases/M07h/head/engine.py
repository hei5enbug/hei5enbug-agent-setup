from dataclasses import dataclass


class RenderFailure(Exception):
    def __init__(self, message, *, retryable=False):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class Ticket:
    ordinal: int
    document: str


@dataclass(frozen=True)
class Outcome:
    ticket: Ticket
    payload: bytes | None = None
    failure: str | None = None
    retryable: bool = False

    @property
    def succeeded(self):
        return self.failure is None


def render_all(tickets, engine):
    """Render tickets independently and preserve each ticket's original ordinal.

    The adapter returns bytes on success. Empty bytes are valid, for example
    when the requested view suppresses every field of a document.
    """
    rendered = []
    for ticket in tickets:
        try:
            payload = engine.render(ticket.document)
        except RenderFailure as error:
            rendered.append(Outcome(ticket, failure=str(error), retryable=error.retryable))
        else:
            rendered.append(Outcome(ticket, payload=payload))
    return tuple(rendered)
