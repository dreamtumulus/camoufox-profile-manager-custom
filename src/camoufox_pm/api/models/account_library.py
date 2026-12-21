"""API models for the account library: the accounts, a check of proxies, and deleting."""

from typing import Literal

from pydantic import BaseModel, Field


class AccountOptions(BaseModel):
    """What is chosen once for every account of one submission."""

    os: Literal["windows", "macos", "linux"] = "windows"
    source: Literal["fpgen", "preset"] = Field(
        default="fpgen", description="A generated device, or a real device preset"
    )
    languages: str = Field(default="en-US, en", max_length=200)
    timezone: str = Field(
        default="", max_length=64, description="Empty: the timezone follows the proxy"
    )
    webrtc: Literal["replace", "none", "real", "forward"] = "replace"


class AccountCheck(BaseModel):
    """What the last check of an account's proxy came to. A failed one keeps the address it had."""

    ok: bool
    ip: str | None = None
    country: str | None = None
    latency_ms: int | None = None
    error: str | None = None
    checked_at: str | None = None


class AccountData(BaseModel):
    id: str
    seq: int = Field(..., description="Rows are numbered as they are added")
    group: str
    email: str
    proxy: str = Field(..., description="scheme://host:port; never the user name or password")
    proxy_order: int = Field(..., description="The proxy's place among its group's proxies")
    check: AccountCheck
    options: AccountOptions
    preset_id: str | None = Field(
        default=None, description="The real device preset of its fingerprint; null with fpgen"
    )
    cores: int | None = None
    memory_gb: int | None = None
    browser_major: int | None = None
    added_at: str
    busy: bool = Field(..., description="RPA onboarding has its browser open")


class AccountsData(BaseModel):
    accounts: list[AccountData]


class CheckRequest(BaseModel):
    group: str = Field(..., max_length=200)
    emails: str = Field(..., max_length=64_000, description="One email a line")
    proxies: str = Field(
        default="",
        max_length=64_000,
        description="One proxy a line; empty to use the proxies the group has",
    )
    options: AccountOptions = Field(default_factory=AccountOptions)


class LineProblem(BaseModel):
    kind: str = Field(
        ...,
        description=(
            "A proxy: `format`, `repeated`. An email: `invalid`, `in_group`, `repeated`, "
            "`no_proxy`, `fingerprint`, `failed`"
        ),
    )
    line: int | None = Field(default=None, description="With `repeated`: the earlier line")


class CheckedProxy(BaseModel):
    n: int = Field(..., description="The line it was pasted on, or its place in the group")
    display: str = Field(..., description="The proxy with its password masked")
    address: str | None = Field(default=None, description="scheme://host:port, when it was read")
    problem: LineProblem | None = None
    state: Literal["checking", "ok", "bad"]
    round: int = Field(..., description="Which of its rounds it is on")
    check: AccountCheck | None = None
    given: int = Field(..., description="How many emails get it")


class CheckedEmail(BaseModel):
    n: int
    email: str
    problem: LineProblem | None = None
    proxy: int | None = Field(default=None, description="The proxy line it gets")
    state: Literal["waiting", "adding", "added"]


class CheckData(BaseModel):
    """A submission as it stands: its proxies, and what becomes of each email."""

    id: str
    group: str
    stage: Literal["checking", "checked", "adding", "done"]
    pasted: bool = Field(..., description="False when the group's own proxies are used")
    rounds: int = Field(..., description="How many rounds a failing proxy is checked in all")
    fresh_after: int | None = Field(
        default=None, description="Rows numbered after this are the ones this submission added"
    )
    proxies: list[CheckedProxy]
    emails: list[CheckedEmail]


class DeleteRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1, max_length=1000)


class DeleteSkipped(BaseModel):
    id: str
    reason: Literal["not_found", "busy"]


class DeleteData(BaseModel):
    deleted: list[str]
    skipped: list[DeleteSkipped]
