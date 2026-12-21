"""API models for RPA onboarding: the connection, the systems, the scope and the records."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ConnectionData(BaseModel):
    """The saved address and key as they may be shown. The key itself never leaves the server."""

    saved: bool = Field(
        ..., description="Whether an address and a key are saved on this installation"
    )
    url: str = Field(
        ..., description="The platform's address; the usual one while nothing is saved"
    )
    preview: str | None = Field(
        default=None,
        description="The key's first twelve characters and last four; less of a short key",
    )
    key_name: str | None = Field(
        default=None, description="What the platform calls this key, when it says"
    )
    read_at: str | None = Field(default=None, description="When the platform last accepted the key")
    refused: bool = Field(default=False, description="The platform refused the key when last asked")
    refused_at: str | None = None
    encrypted: bool | None = Field(
        default=None,
        description="False when the key is kept unencrypted for want of CPM_SECRET_KEY",
    )


class ConnectionRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=500)
    key: str = Field(..., min_length=1, max_length=2000)


class ConnectionSavedData(BaseModel):
    connection: ConnectionData
    replaced: bool = Field(..., description="Another address or key was saved before")


class SystemOption(BaseModel):
    """One live choice for a parameter; a group's also says which node it is of."""

    value: str
    label: str
    node: str | None = Field(default=None, description="The node a group belongs to")


class SystemParam(BaseModel):
    """A parameter a system asks for, as a field a form can show."""

    key: str
    label: str = Field(..., description="The platform's own title for it, or the key")
    type: Literal["text", "number", "select"]
    required: bool
    options: list[SystemOption] | None = Field(default=None, description="For a select")
    hint: str | None = Field(default=None, description="The platform's own description of it")
    placeholder: str | None = Field(
        default=None, description="The platform's own text for an empty choice"
    )


class SystemData(BaseModel):
    """A system of the RPA platform that accounts can be onboarded to."""

    code: str
    name: str = Field(..., description="As the platform's system management calls it")
    version: str = Field(..., description="The version that has the two onboarding flows")
    open: bool = Field(
        ...,
        description="Whether the platform has it open. Opening and closing is done on the platform",
    )
    params: list[SystemParam]
    params_supported: bool = Field(
        ...,
        description="False when the system asks for a parameter this app cannot show yet",
    )
    picked: bool = Field(..., description="Ticked on this installation, to be onboarded to")
    values: dict[str, str] = Field(..., description="What is filled in for it on this installation")


class SystemsData(BaseModel):
    connection: ConnectionData
    systems: list[SystemData]
    problem: str | None = Field(
        default=None,
        description=(
            "Why the systems could not be read: `rpa_key_refused`, `rpa_unavailable` or "
            "`rpa_response_invalid`. The list is then empty"
        ),
    )


class PickedRequest(BaseModel):
    picked: bool


class PickedData(BaseModel):
    code: str
    picked: bool


class ParamsRequest(BaseModel):
    values: dict[str, str] = Field(..., max_length=50)


class ParamsData(BaseModel):
    code: str
    values: dict[str, str]


class ScopeGroup(BaseModel):
    #: A group of the account library is told by its name: `id` and `name` are the same.
    id: str
    name: str
    #: How many accounts the group has.
    size: int


class ScopeRow(BaseModel):
    #: The id of the account's row in the account library. Named as the
    #: onboarding tables name it, where it was a profile's before the library.
    profile_id: str
    email: str
    #: Where the account's proxy came out when last checked.
    exit_ip: str | None = None
    #: Whether that check passed. An account whose proxy failed can be onboarded all the same.
    proxy_ok: bool = True
    #: The codes of the systems this account is on already.
    onboarded: list[str]
    #: The newest result for each system that has a record; "failed" or
    #: "unknown" with the system not onboarded is what a retry is offered for.
    last_results: dict[str, Literal["done", "failed", "unknown"]] = Field(default_factory=dict)
    #: Why the newest record says what it says, by system, when it kept a reason.
    last_reasons: dict[str, str] = Field(default_factory=dict)


class ScopeData(BaseModel):
    groups: list[ScopeGroup]
    #: The group whose accounts `rows` are; None when there is no group to choose.
    group: str | None = None
    rows: list[ScopeRow]


class AutoRowData(BaseModel):
    """One row of the auto-onboarding queue, as the screen shows it."""

    position: int
    profile_id: str
    email: str
    #: queued / running / done / failed / timeout / interrupted / skipped.
    state: str
    reason: str | None = None


class AutoRunData(BaseModel):
    """The run itself: which group it came from and how it ended."""

    id: str
    state: str
    pause_reason: str | None = None
    scope_group_id: str = ""
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    last_error: str | None = None


class AutoData(BaseModel):
    #: idle / running / paused / done / cancelled.
    state: str
    pause_reason: str | None = None
    run: AutoRunData | None = None
    rows: list[AutoRowData] = Field(default_factory=list)


class ScopeRequest(BaseModel):
    group: str = Field(..., min_length=1, max_length=120)


class RecordData(BaseModel):
    #: Runs in the order the onboardings happened; what `before` takes.
    id: int
    at: datetime
    #: The account's row in the account library, still there or not; for a
    #: record from before the library, the profile.
    profile_id: str
    #: Empty for an account of the account library, which is called by its
    #: address alone; for a record from before it, what the profile was called then.
    profile_name: str
    email: str
    system: str
    system_name: str
    #: The platform's number for the order; None when it failed before one was given.
    order_no: str | None = None
    result: Literal["done", "failed", "unknown"]
    #: The platform's own words when it failed or gave no clear result; None when the
    #: account was created, or when the platform gave no reason.
    reason: str | None = None


class RecordsData(BaseModel):
    records: list[RecordData]
    #: Every record the caller may see, whatever the page.
    total: int
    #: How many are older than the last of `records`.
    left: int


class FirefoxData(BaseModel):
    #: "opening" and "closing" are seen by whoever looks while another request is at it.
    state: Literal["closed", "opening", "open", "closing"]


class RowOpenData(BaseModel):
    profile_id: str
    #: "launched" when this call started the browser; "already_running" when it was open.
    browser: Literal["launched", "already_running"]
    #: The page the browser was sent to.
    url: str
    #: The codes of the systems the browser is now watched for: an authorize
    #: link is opened for each when it goes from the sign-in page to onboarding.
    #: Empty when nothing is chosen or the platform could not be read.
    systems: list[str] = Field(default_factory=list)


class SystemProgress(BaseModel):
    #: "waiting" for the browser to go from sign-in to onboarding;
    #: "waiting_page"/"waiting_login" while a retry loads its own
    #: claude.ai/new (or waits for sign-in first); "applying"
    #: for an order number; "fetching" the link; "queued" behind another order;
    #: "opened" once the link is open in a tab; "awaiting_copy" once that tab
    #: shows the code and its Copy code button is waited for; "submitting" the
    #: code; then "onboarded", "unknown" for a result to be verified, or "failed".
    state: Literal[
        "waiting",
        "waiting_page",
        "waiting_login",
        "applying",
        "fetching",
        "queued",
        "opened",
        "awaiting_copy",
        "submitting",
        "onboarded",
        "unknown",
        "failed",
    ]
    #: Why it failed, by this app's code.
    reason: str | None = None
    #: The platform's own words: its code and message when it refused, or why
    #: the system did not create the account.
    message: str | None = None
    order_no: str | None = None


class ProgressData(BaseModel):
    #: { account id: { system code: how far it has come } }, for the rows being watched.
    rows: dict[str, dict[str, SystemProgress]]


class AutomationSettings(BaseModel):
    """What the program may do inside an account's browser on its own, and how."""

    #: The master switch.
    enabled: bool
    #: CPM_AUTOMATION_ENABLED decides the switch; it cannot be changed here.
    locked: bool
    human_level: Literal["off", "basic", "realistic"]
    #: Whether the shared Authentik password is saved. The password is never returned.
    password_saved: bool


class AutomationSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class AutomationHumanLevelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Literal["off", "basic", "realistic"]


class AutomationPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(..., min_length=1, max_length=500)
