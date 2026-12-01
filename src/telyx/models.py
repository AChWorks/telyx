"""One request contract shared by the local API and AI adapters."""
from typing import Literal

from pydantic import Field, model_validator
from .config import StrictModel, Network


class AccountScope(StrictModel):
    network: Network
    account: str = Field(min_length=1)


class Scope(AccountScope):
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


class BotOperation(Operation):
    timeout_seconds: float = Field(default=30, gt=0, allow_inf_nan=False)


class BotCreate(BotOperation):
    username: str = Field(min_length=1)
    name: str = Field(min_length=1)


class BotCommand(StrictModel):
    command: str
    description: str


BotSetting = Literal["name", "description", "short_description", "commands"]


class BotInspect(Scope):
    timeout_seconds: float = Field(default=30, gt=0, allow_inf_nan=False)
    language_code: str | None = None


class BotConfigure(BotOperation):
    setting: BotSetting
    value: str | list[BotCommand]
    language_code: str | None = None

    @model_validator(mode="after")
    def matching_value(self):
        if (self.setting == "commands") != isinstance(self.value, list):
            raise ValueError("setting value type mismatch")
        return self


LIFECYCLE_MUTATIONS = frozenset(("bot_create", "bot_configure", "bot_rotate", "bot_delete"))
MUTATIONS = LIFECYCLE_MUTATIONS | {"send", "click"}


REQUESTS = {
    "account_identity": AccountScope, "bot_inspect": BotInspect,
    "bot_create": BotCreate, "bot_configure": BotConfigure,
    "bot_rotate": BotOperation, "bot_delete": BotOperation,
    "identity": Scope, "history": History, "events": Events, "operation": Operation,
    "send": Send, "click": Click,
}
