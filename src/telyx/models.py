"""One request contract shared by the local API and AI adapters."""
from pydantic import Field
from .config import StrictModel, Network


class Scope(StrictModel):
    network: Network
    account: str = Field(min_length=1)
    target: str = Field(min_length=1)


class History(Scope):
    limit: int = Field(default=20, gt=0)
    before_id: int | None = Field(default=None, gt=0)


class Events(Scope):
    after: int = Field(default=0, ge=0)
    limit: int = Field(default=100, gt=0)


class Operation(Scope):
    operation_id: str = Field(min_length=1)


class Send(Operation):
    text: str = Field(min_length=1)


class Click(Operation):
    message_id: int = Field(gt=0)
    row: int = Field(ge=0)
    column: int = Field(ge=0)
    callback_key: str = Field(min_length=1)


REQUESTS = {
    "identity": Scope, "history": History, "events": Events, "operation": Operation,
    "send": Send, "click": Click,
}
