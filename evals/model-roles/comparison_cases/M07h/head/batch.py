from dataclasses import dataclass

from engine import Ticket, render_all
from wire import response


@dataclass(frozen=True)
class Batch:
    outcomes: tuple

    def view(self):
        return response(self.outcomes)


def export(documents, engine):
    """Each input position has its own result, including repeated document names."""
    tickets = tuple(Ticket(ordinal, document) for ordinal, document in enumerate(documents))
    return Batch(render_all(tickets, engine))


def retry(batch, engine):
    """Rerun only transient failures and keep all other previous outcomes.

    Work may run in name order, but the response must preserve original input
    order and positions.
    """
    retry_tickets = sorted(
        (row.ticket for row in batch.outcomes if row.retryable),
        key=lambda ticket: (ticket.document.casefold(), ticket.ordinal),
    )
    merged = list(batch.outcomes)
    for ordinal, outcome in enumerate(render_all(retry_tickets, engine)):
        merged[ordinal] = outcome
    return Batch(tuple(merged))
